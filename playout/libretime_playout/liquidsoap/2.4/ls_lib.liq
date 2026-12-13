def gateway(args)
  command = "timeout --signal=KILL 45 libretime-playout-notify #{args} &"
  log(command)
  process.run(command)
end

# Per-track fade envelope for the scheduled queues, replacing the 1.x-era
# fade.in/fade.out pair. On Liquidsoap 2.4 a fade.out wrapped around a fade.in
# mutes its source entirely (measured: -91 dB from a prepared, selected track),
# so the envelope is computed here from the liq_fade_in/out annotations that
# playout attaches to each request. Adapted from the Liquidsoap 2.3 work in
# stefanolanci/libretime-trixie.
def track_fade_envelope(~id, s)
  fade_in = ref(0.)
  fade_out = ref(0.)

  def clamp_fade(v)
    if v < 0. then 0.
    elsif v > 30. then 30.
    else v end
  end

  def read_fade(m, key, current)
    if m[key] == "" then 0.
    else clamp_fade(float_of_string(default=current, m[key])) end
  end

  def update_fades(m)
    fade_in := read_fade(m, "liq_fade_in", fade_in())
    fade_out := read_fade(m, "liq_fade_out", fade_out())
    log("FADEDBG in=#{fade_in()} out=#{fade_out()}")
    m
  end

  s = metadata.map(update_fades, s)

  def gain()
    elapsed = source.elapsed(s)
    remaining = source.remaining(s)

    in_gain =
      if fade_in() <= 0. then 1.
      elsif elapsed <= 0. then 0.
      elsif elapsed >= fade_in() then 1.
      else elapsed / fade_in() end

    out_gain =
      if fade_out() <= 0. then 1.
      elsif remaining <= 0. then 1.
      elsif remaining >= fade_out() then 1.
      else remaining / fade_out() end

    if in_gain < out_gain then in_gain else out_gain end
  end

  amplify(id=id, override=null, gain, s)
end

def notify(m)
  gateway("media '#{m['schedule_table_id']}'")
end

def notify_queue(m)
  f = !dynamic_metadata_callback
  ignore(f(m))
  notify(m)
  m
end

def notify_stream(m)
  if !web_stream_id != "-1" then
    json_str = string.replace(pattern="\n",(fun (_) -> ""), json_of(m))
    #if a string has a single apostrophe in it, let's comment it out by ending the string before right before it
    #escaping the apostrophe, and then starting a new string right after it. This is why we use 3 apostrophes.
    json_str = string.replace(pattern="'",(fun (_) -> "'\''"), json_str)

    gateway("webstream '#{!web_stream_id}' '#{json_str}'")
  end
end

# A function applied to each metadata chunk
def append_title(m) =
  log("Using message format #{message_format()}")

  if list.assoc.mem("mapped", m) then
    # protection against applying this function twice. It shouldn't be happening and bug
    # file with Liquidsoap.
    m
  else
      if message_format() == "1" then
        [("title", "#{show_name()} - #{m['artist']} - #{m['title']}"), ("mapped", "true")]
      elsif message_format() == "2" then
        [("title", "#{station_name()} - #{show_name()}"), ("mapped", "true")]
      else
        if "#{m['artist']}" == "" then
          [("title", "#{m['title']}"), ("mapped", "true")]
        else
          [("title", "#{m['artist']} - #{m['title']}"), ("mapped", "true")]
        end
     end
  end
end

def transition(a,b) =
  log("transition called...")
  add(
    normalize=false,
    [
      sequence([
        blank(duration=0.01),
        fade.in(duration=input_fade_transition(), b)
      ]),
      fade.out(duration=input_fade_transition(), a)
    ]
  )
end

# we need this function for special transition case(from default to queue) we don't want
# the transition fade to have effect on the first song that would be played switching out
# of the default(silent) source
def transition_default(a,b) =
  log("transition called...")
  if !just_switched then
      just_switched := false
      add(
        normalize=false,
        [
          sequence([
            blank(duration=0.01),
            fade.in(duration=input_fade_transition(), b)
          ]),
          fade.out(duration=input_fade_transition(), a)
        ]
      )
  else
    just_switched := false
    b
  end
end

# Define a transition that fades out the old source, adds a single, and then plays the
# new source
def to_live(old,new) =
  # Fade out old source
  old = fade.out(old)
  # Compose this in sequence with the new source
  sequence([old,new])
end


def make_ouput_on_connect_handler(stream)
  def on_connect()
    gateway("stream '#{stream}' '#{boot_timestamp}'")
  end
  on_connect
end

def make_ouput_on_error_handler(stream)
  # Liquidsoap >=2.4: on_error receives (labeled restart_in, error) and
  # schedules the retry itself via restart_in(delay); returning a float is
  # the pre-2.4 protocol. Error payloads are records now: message lives on
  # error.methods(err).
  def on_error(~restart_in, err)
    gateway("stream '#{stream}' '#{boot_timestamp}' --error='#{error.methods(err).message}'")
    restart_in(5.)
  end
  on_error
end

def clear_queue(s)
    source.skip(s)
end

# NOTE
# A few values are hardcoded and may be dependent:
#  - the delay in gracetime is linked with the buffer duration of input.http
#    (delay should be a bit less than buffer)
#  - crossing duration should be less than buffer length
#    (at best, a higher duration will be ineffective)

# HTTP input with "restart" command that waits for "stop" to be effected
# before "start" command is issued. Optionally it takes a new URL to play,
# which makes it a convenient replacement for "url".
# In the future, this may become a core feature of the HTTP input.
# TODO If we stop and restart quickly several times in a row,
#   the data bursts accumulate and create buffer overflow.
#   Flushing the buffer on restart could be a good idea, but
#   it would also create an interruptions while the buffer is
#   refilling... on the other hand, this would avoid having to
#   fade using both cross() and switch().buffer=5.,max=15.,,autostart=false
def input.http_restart(~id,~initial_url="http://dummy/url")

  # No mksafe: its fallback latches until the primary starts a NEW TRACK,
  # so relay streams without track metadata play silence forever while the
  # logs report a successful connection. No external buffer either: this
  # input is ffmpeg-backed with its own buffer and self-sync clock; putting
  # a fixed-latency buffer in front of it re-materialises a clocked source
  # for the metadata.map / fallback chain downstream (2.x self-latency
  # inputs may not sit after metadata.map directly).
  source = stereo(buffer(fallible=true, input.http(id=id, initial_url, start=false)))

  def stopped()
    "stopped" == list.hd(server.execute("#{id}.status"), default="")
  end

  server.register(namespace=id,
                  "restart",
                  usage="restart [url]",
                  fun (url) -> begin
                    if url != "" then
                      log(string(server.execute("#{id}.url #{url}")))
                    end
                    log(string(server.execute("#{id}.stop")))
                    add_timeout(0.5,
                      { if stopped() then
                          log(string(server.execute("#{id}.start"))) ;
                          (-1.)
                        else 0.5 end})
                    "Done"
                  end)

  source

end

# Transitions between URL changes in HTTP streams.
def cross_http(~debug=true,~http_input_id,source)
  id = http_input_id
  last_url = ref ("")
  change = ref (false)

  def on_m(m) =
    notify_stream(m)
    changed = m["source_url"] != !last_url
    log("URL now #{m['source_url']} (change: #{changed})")
    if changed then
      if !last_url != "" then change := true end
      last_url := m["source_url"]
    end
    m
  end
  # We use both metadata and status to know about the current URL.
  # Using only metadata may be more precise is crazy corner cases,
  # but it's also asking too much: the metadata may not pass through
  # before the crosser is instantiated.
  # Using only status in crosser misses some info, eg. on first URL.
  source = metadata.map(on_m,source)

  cross_d = 3.

  def crosser(ending, starting)
    url = list.hd(server.execute("#{id}.url"), default="")
    status = list.hd(server.execute("#{id}.status"))
    ignore(on_m([("source_url",url)]))
    if debug then
      log("New track inside HTTP stream")
      log("  status: #{status}")
      log("  need to cross: #{!change}")
      #log("  remaining #{source.remaining(ending.source)} sec before, \
      #       #{source.remaining(starting.source)} sec after")
    end
    if !change then
      change := false
      # In principle one should avoid crossing on a live stream
      # it'd be okay to do it here (eg. use add instead of sequence)
      # because it's only once per URL, but be cautious.
      sequence([fade.out(duration=cross_d,ending.source),fade.in(starting.source)])
    else
      # This is done on tracks inside a single stream.
      # Do NOT cross here or you'll gradually empty the buffer!
      sequence([ending.source,starting.source])
    end
  end

  # (Liquidsoap >=2.4 removed cross()'s conservative label; the default
  # behaviour is the one this call wanted: keep pulling the source.)
  cross(duration=cross_d, crosser, source)

end

# Custom fallback between http and default source with fading of
# beginning and end of HTTP stream.
# It does not take potential URL changes into account, as long as
# they do not interrupt streaming (thanks to the HTTP buffer).
def http_fallback(~http_input_id,~http,~default)
  # Webstream override for the schedule, expressed purely through source
  # readiness - the semantics this function has always intended (2011: the
  # http input was autostart=false and could only ever be selected while
  # playing; the flag and the telnet-status probing were later additions
  # whose polarities fought each other):
  #
  #   - playout starts a stream with http.restart (connects: ready, wins)
  #   - playout ends it with sources.stop_web_stream, which now also stops
  #     the input (not ready: yields to the schedule again)
  #   - drops and reconnects mid-stream are handled here without any
  #     switch involvement: fallback re-selects the first *ready* child,
  #     so the stream resumes the moment it does
  #
  # No predicates are evaluated at runtime: the behaviour is identical on
  # every liquidsoap version whose switch/fallback re-selection policies
  # differ (which is exactly what bit us between 1.4 and 2.x).
  fallback(track_sensitive=false, [http, default])
end
