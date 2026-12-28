# Capability shims: branch ONCE per capability, never per call site.
# (string_of/audio_to_stereo still compile on today's newest engines; the
# shims future-proof against upstream removal without touching call sites.)
%ifversion >= 2.2
def to_string(x)
  string(x)
end
%else
def to_string(x)
  string_of(x)
end
%endif

# id is REQUIRED: forwarding an empty id yields a source whose id is ""
# and stock 2.2.4 then refuses to start anything downstream of it
# (Conf.Invalid(".2") on log creation) — measured in the engine matrix.
%ifversion >= 2.3
def to_stereo(~id, s)
  stereo(id=id, s)
end
%else
def to_stereo(~id, s)
  audio_to_stereo(id=id, s)
end
%endif

boot_timestamp = to_string(time())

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

    l = to_stereo(id="queue_src", l)
%ifversion >= 2.3
    l = cue_cut(cue_in_metadata="liq_cue_in", cue_out_metadata="liq_cue_out", l)
%else
%ifversion >= 2.2
    # 2.2.x made EVERY cue_cut argument mandatory (callbacks included)
    l = cue_cut(id="cue", cue_in_metadata="liq_cue_in", cue_out_metadata="liq_cue_out",
                on_cue_in=fun (n) -> n, on_cue_out=fun (n) -> n, l)
%else
    l = cue_cut(cue_in_metadata="liq_cue_in", cue_out_metadata="liq_cue_out", l)
%endif
%endif
    l = amplify(1., override="replay_gain", l)

    # Fade the tracks to avoid hard cuts in between two tracks and at the end of the shows.
    # Liquidsoap reads the fade in/out durations from the annotation "liq_fade_in/out" which
    # value can be set via Libretime settings.
%ifversion >= 2.4
    # fade.in+fade.out chained mutes on 2.4 (measured); one envelope over
    # the same liq_fade_* annotations replaces the pair
    l = track_fade_envelope(id="fade:#{this_source_id}", l)
%else
    l = fade.in(track_sensitive=true, l)
    l = fade.out(track_sensitive=true, l)
%endif

    l = metadata.map(notify_queue,l)
    # The relay machinery no longer wraps the SCHEDULE chains:
    # cross_http belongs to the webstream lane (its own source, below),
    # so schedule metadata never masquerades as webstream now-playing;
    # http_fallback stays but PINNED off in ls_lib — it is the
    # infallibility shield add(normalize=false, !sources) requires
    # (see the origin analysis registered with the 2.3.x canary).
    l = http_fallback(http_input_id="http", http=l, default=l)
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
# live children (blank lane included), costing a constant ~14 dB versus the
# 1.4-era script. The argument was live until the 1.4->2.0 port (0bf2b1bfd)
# commented it out; nothing since then restored it. See #3437.
queue = add(!sources, normalize=false)
queue = insert_metadata(queue)
dynamic_metadata_callback := queue.insert_metadata

output.dummy(fallible=true, queue)

# The webstream lane (#3427 rework, rebased onto the unified script):
# WHEN the stream may be on air is decided by the calendar flag playout
# itself sets (sources.start/stop_web_stream at the row's seconds) — a
# flag only our scheduler touches cannot lie and has no per-version
# behavior. WHETHER it is there while the flag holds is decided purely
# by readiness: a switch child that is not playing is never chosen, and
# the fallback yields to the schedule. Nothing on this path polls the
# engine for status — the historical bug was a polled witness with a
# mismatched polarity, answering differently per Liquidsoap version.
http = input.http_restart(id="http")
http = cross_http(http_input_id="http", http)
web_stream = switch(track_sensitive=false, [({!web_stream_enabled}, http)])
stream_queue = fallback(track_sensitive=false, [web_stream, queue])

ignore(output.dummy(queue, fallible=true))

def web_stream_set_id(value)
    web_stream_id := value
    to_string(!web_stream_id)
end

def web_stream_get_id()
    to_string(!web_stream_id)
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
                fun (_) -> begin log("sources.stop_web_stream") web_stream_enabled := false
                    ignore(server.execute("http.forget"))
                    ignore(server.execute("http.stop"))
                    "disabled" end)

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

def input_main_on_connect(_) update_source_status("master_dj", true) end
def input_main_on_disconnect() update_source_status("master_dj", false) end
def input_show_on_connect(_) update_source_status("live_dj", true) end
def input_show_on_disconnect() update_source_status("live_dj", false) end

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

s = switch(id="switch:blank+schedule",
            track_sensitive=false,
            transitions=[transition_default, transition],
            [({!schedule_streaming}, stream_queue), ({true}, default)]
    )

s = if input_show_port != 0 and input_show_mount != "" then
    input_show_source =
        to_stereo(
            id="harbor_show_src",
            input.harbor(id="harbor:input_show",
                input_show_mount,
                port=input_show_port,
                auth=make_input_auth_handler("show"),
                max=40.,
                on_connect=input_show_on_connect,
                on_disconnect=input_show_on_disconnect))

    ignore(output.dummy(input_show_source, fallible=true))

    switch(id="switch:blank+schedule+show",
            track_sensitive=false,
            transitions=[transition, transition],
            [({!input_show_streaming}, input_show_source), ({true}, s)]
        )
else
    s
end

s = if input_main_port != 0 and input_main_mount != "" then
    input_main_source =
        to_stereo(
            id="harbor_main_src",
            input.harbor(id="harbor:input_main",
                input_main_mount,
                port=input_main_port,
                auth=make_input_auth_handler("main"),
                max=40.,
                on_connect=input_main_on_connect,
                on_disconnect=input_main_on_disconnect))

    ignore(output.dummy(input_main_source, fallible=true))

    switch(id="switch:blank+schedule+show+main",
            track_sensitive=false,
            transitions=[transition, transition],
            [({!input_main_streaming}, input_main_source), ({true}, s)]
        )
else
    s
end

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
