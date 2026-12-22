boot_timestamp = string(time())

web_stream_enabled = ref(false)
web_stream_id = ref( '-1')

show_name = interactive.string("show_name", "")

dynamic_metadata_callback = ref (fun (~new_track=false, _) -> begin ignore(new_track) end)

just_switched = ref (false)

%include "ls_lib.liq"

sources = ref([])
source_id = ref (0)

def create_source()
    this_source_id = !source_id
    l = request.queue(id="s#{this_source_id}")#, length=0.5

    l = stereo(id="queue_src", l)
    # cue_cut is gone in 2.4 - cue points (liq_cue_in/out) are applied natively
    # during request resolution, which the 2.4 startup log confirms.
    l = amplify(1., override="replay_gain", l)

    # Fade the tracks to avoid hard cuts in between two tracks and at the end
    # of the shows. The fade.in/fade.out pair cannot be used here: on 2.4 a
    # fade.out chained after a fade.in mutes the source completely (measured:
    # mean -91 dB out of a prepared, selected track; either operator alone and
    # the reversed order are audible). One envelope over the annotations
    # playout sends (liq_fade_in/out) replaces both - the approach proven on
    # Liquidsoap 2.3 by stefanolanci/libretime-trixie.
    l = track_fade_envelope(id="fade:#{this_source_id}", l)

    l = metadata.map(notify_queue,l)
    l = metadata.map(id="map_metadata:schedule", update=false, append_title, l)
    sources := list.append([l], !sources)
    server.register(namespace="queues",
                "s#{this_source_id}_skip",
                fun (_) -> begin log("queues.s#{this_source_id}_skip")
                    clear_queue(l)
                    "Done"
                end)
    source_id := !source_id + 1
end

enable_replaygain_metadata()

create_source()
create_source()
create_source()
create_source()

# normalize=false is not cosmetic: add() divides the mix by the number of
# live children (blank lane included), costing a constant ~12 dB versus the
# 1.4-era script (restored on 2.1 in fix/add-normalize; same port-comment
# lineage, measured constant penalty on 2.4.0 too). See #3437.
queue = add(!sources, normalize=false)
queue = insert_metadata(queue)
dynamic_metadata_callback := queue.insert_metadata

output.dummy(fallible=true, queue)

# Webstream input, ported from the 1.4 script: an http source with a
# runtime `http.restart <url>` command, crossfades between URL changes,
# and an http_fallback so the scheduled branch plays the stream whenever
# the http input is connected - no extra switch branch required.
http = input.http_restart(id="http")
# (cross_http dropped on 2.4: cross() forces its child infallible, zombie-
# ready http lane then stalls the shared output clock - measured 2.4.0-1build9)
output.dummy(fallible=true, http)
stream_queue = http_fallback(http_input_id="http", http=http, default=queue)

# Program source: the world as scheduled (queue + relay) BEFORE live harbor
# inputs are mixed in. Private studio feeds (stream.outputs source=program)
# tap this so a host returning audio through harbor never monitors her own
# voice back; listeners keep tapping master below.
program_source = stream_queue

ignore(output.dummy(queue, fallible=true))

def web_stream_set_id(value)
    web_stream_id := value
    string(!web_stream_id)
end

def web_stream_get_id()
    string(!web_stream_id)
end

server.register(namespace="sources",
                description="Start webstream source",
                "start_web_stream",
                fun (_) -> begin log("sources.start_web_stream")
                    notify([("schedule_table_id", !web_stream_id)])
                    web_stream_enabled := true "enabled" end)
server.register(namespace="sources",
                description="Stop webstream source",
                "stop_web_stream",
                fun (_) -> begin log("sources.stop_web_stream") web_stream_enabled := false ignore(server.execute("http.stop")) "disabled" end)

server.register(namespace="web_stream",
                description="Set the web stream id",
                "set_id",
                fun (s) -> begin log("web_stream.set_id") web_stream_set_id(s) end)

server.register(namespace="web_stream",
                description="Get the web stream id",
                "get_id",
                fun (_) -> begin log("web_stream.get_id") web_stream_get_id() end)

default = amplify(id="silence_src", 0.00001, noise())

def map_message_offline(_) =
  [("title", message_offline())]
end

default = metadata.map(id="map_metadata:offline", map_message_offline, default)
ignore(output.dummy(default, fallible=true))

input_main_streaming = ref (false)
input_show_streaming = ref (false)
schedule_streaming = ref (false)

def start_input_main() input_main_streaming := true end
def stop_input_main() input_main_streaming := false end
def start_input_show() input_show_streaming := true end
def stop_input_show() input_show_streaming := false end
def start_schedule() schedule_streaming := true; just_switched := true end
def stop_schedule() schedule_streaming := false end

def update_source_status(sourcename, status) =
    gateway("live '#{sourcename}' '#{status}'")
end

def input_main_on_connect(_)
    update_source_status("master_dj", true)
    if auto_switch then start_input_main() end
end
def input_main_on_disconnect()
    if auto_transition then stop_input_main() end
    update_source_status("master_dj", false)
end
def input_show_on_connect(_)
    update_source_status("live_dj", true)
    if auto_switch then start_input_show() end
end
def input_show_on_disconnect()
    if auto_transition then stop_input_show() end
    update_source_status("live_dj", false)
end

def make_input_auth_handler(input_name)
    def auth_handler(args)
        log("user '#{args.user}' connected", label="#{input_name}_input")

        # Check auth based on return value from auth script
        ret = test_process("libretime-playout-notify live-auth '#{input_name}' '#{args.user}' '#{args.password}'")
        if ret then
            log("user '#{args.user}' authenticated", label="#{input_name}_input")
        else
            log("user '#{args.user}' auth failed", label="#{input_name}_input",level=2)
        end

        ret
    end
    auth_handler
end

s = fallback(id="fb:blank+schedule", track_sensitive=false, [stream_queue, default])

s = if input_main_port != 0 and input_main_mount != "" then
    input_main_source =
        stereo(
            input.harbor(id="harbor:input_main",
                input_main_mount,
                port=input_main_port,
                transport=harbor_transport,
                auth=make_input_auth_handler("main"),
                # Pre-buffer 3s of audio (10s reservoir): take-over is same-
                # second where the old default waited behind the engine's
                # trust window (measured A/B on 2.1.3; trade-off: 3s of
                # buffered audio before air, only while ramping up).
                buffer=3.,
                max=10.,
                on_connect=input_main_on_connect,
                on_disconnect=input_main_on_disconnect))

    ignore(output.dummy(input_main_source, fallible=true))

    if input_show_port != 0 and input_show_mount != "" then
        input_show_source =
            stereo(
                input.harbor(id="harbor:input_show",
                    input_show_mount,
                    port=input_show_port,
                    transport=harbor_transport,
                    auth=make_input_auth_handler("show"),
                    buffer=3.,
                    max=10.,
                    on_connect=input_show_on_connect,
                    on_disconnect=input_show_on_disconnect))

        ignore(output.dummy(input_show_source, fallible=true))
        fallback(id="fb:live+schedule", track_sensitive=false,
            [input_main_source, input_show_source, s])
    else
        fallback(id="fb:live+schedule", track_sensitive=false,
            [input_main_source, s])
        end
else if input_show_port != 0 and input_show_mount != "" then
    input_show_source =
        stereo(
            input.harbor(id="harbor:input_show",
                input_show_mount,
                port=input_show_port,
                transport=harbor_transport,
                auth=make_input_auth_handler("show"),
                buffer=3.,
                max=10.,
                on_connect=input_show_on_connect,
                on_disconnect=input_show_on_disconnect))

    ignore(output.dummy(input_show_source, fallible=true))

    fallback(id="fb:live+schedule", track_sensitive=false,
        [input_show_source, s])
else
    s
end end

# Live inputs above the schedule above the offline blank, routed purely by
# source readiness - the same doctrine as http_fallback above. The old
# predicate switches could never select a harbor source that became ready
# after selection (Liquidsoap >=2.x re-selects on predicate flips, not on
# child readiness; measured on 2.1.3 and 2.4.0): a connected DJ authenticated
# and never reached air, and the refs' polarity had been inverted since the
# 1.4 era anyway. A harbor source is ready exactly while a client streams,
# so connect = on air, disconnect = schedule resumes. The sources.start/stop
# commands and their refs remain for playout bookkeeping and notifications.

server.register(namespace="sources",
    description="Stop main input source.",
    usage="stop_input_main",
    "stop_input_main",
    fun (_) -> begin log("sources.stop_input_main") stop_input_main() "Done" end)
server.register(namespace="sources",
    description="Start main input source.",
    usage="start_input_main",
    "start_input_main",
    fun (_) -> begin log("sources.start_input_main") start_input_main() "Done" end)
server.register(namespace="sources",
    description="Stop show input source.",
    usage="stop_input_show",
    "stop_input_show",
    fun (_) -> begin log("sources.stop_input_show") stop_input_show() "Done" end)
server.register(namespace="sources",
    description="Start show input source.",
    usage="start_input_show",
    "start_input_show",
    fun (_) -> begin log("sources.start_input_show") start_input_show() "Done" end)
server.register(namespace="sources",
    description="Stop schedule source.",
    usage="stop_schedule",
    "stop_schedule",
    fun (_) -> begin log("sources.stop_schedule") stop_schedule() "Done" end)
server.register(namespace="sources",
    description="Start schedule source.",
    usage="start_schedule",
    "start_schedule",
    fun (_) -> begin log("sources.start_schedule") start_schedule() "Done" end)
