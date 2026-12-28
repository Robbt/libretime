def gateway(args)
  command = "timeout --signal=KILL 45 libretime-playout-notify #{args} &"
  log(command)
  process.run(command)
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

# liquidsoap 2.x json_of() renders a metadata LIST as an array of
# [k,v] pairs; the notify-webstream-data endpoint does json_decode +
# isset($data_arr->title), i.e. it requires a JSON OBJECT (measured
# dead on 2.1-2.4 in the engine matrix CI). Serialize the API-relevant
# keys explicitly with the engine's own JSON-compatible escaper
# (string.quote). Dialect facts measured on the supported line that
# shape this code: templates cannot contain nested quotes, the &
# operator does not parse on 2.1.3, and no pair-destructuring form
# unifies under list.map — so: key list + m[k] assoc access + single-
# argument lambdas, composed with positional string.concat.
def json_opt(m, k) =
  if list.assoc.mem(k, m) then
    string.concat([string.quote(k), ":", string.quote(m[k])])
  else
    ""
  end
end

def json_object(m) =
  keys = ["title","artist","album","songwriter","composer",
          "initial_uri","media_id","schedule_table_id",
          # relay-lane identity: with #3427 the lane's own metadata
          # flows here, and source_url/icy tags are what shoutcast-
          # style inputs actually emit
          "source_url","icy-name","icy-description"]
  fields = list.filter(fun (s) -> s != "", list.map(fun (k) -> json_opt(m, k), keys))
  string.concat(["{", string.concat(separator=",", fields), "}"])
end

def notify_stream(m)
  if !web_stream_id != "-1" then
    json_str = json_object(m)
    # Shell-dance for the notify argv: end the single-quoted segment,
    # emit an escaped apostrophe, reopen. On 2.x the replacement MUST
    # be "'\\''" — a bare "\'" is now parsed as an escaped quote and
    # silently degrades to ''' (measured: apostrophes in
    # titles corrupted every later argv token).
    json_str = string.replace(pattern="'",(fun (_) -> "'\\''"), json_str)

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

# 2.4.1 turned on_error into a labeled callback: it receives a restart_in
# setter and returns unit (measured: the old (_) -> float signature is a
# type error on 2.4.1's output.icecast/shoutcast).
%ifversion >= 2.4.1
def make_ouput_on_error_handler(stream)
  def on_error(~restart_in, msg)
    gateway("stream '#{stream}' '#{boot_timestamp}' --error='#{msg}'")
    restart_in(5.)
  end
  on_error
end
%else
def make_ouput_on_error_handler(stream)
  def on_error(msg)
    gateway("stream '#{stream}' '#{boot_timestamp}' --error='#{msg}'")
    5.
  end
  on_error
end
%endif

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
  # so relay streams (which rarely announce tracks) would play silence
  # forever while logs claim "connected". The input stays fallible and
  # the lane hands over purely by readiness. The small buffer absorbs
  # reconnect jitter and bounds audio held against a stopped stream;
  # no autostart: playout connects the input, boot never does.
  # (max= measured OK 2.1.3 through 2.4.1.)
  source = to_stereo(id="stereo:#{id}",
                     buffer(max=2., input.http(id=id, initial_url,
                                               start=false)))

  def stopped()
    "stopped" == list.hd(server.execute("#{id}.status"), default="")
  end

  # URL memory restores the 1.4 guarantee that setting a new URL does
  # not disturb an ongoing connection: a schedule refresh re-pushing the
  # stream already on air must not reconnect it (every reconnect was an
  # audible dropout). Tracked from playout's own commands only — no
  # status polling, no engine opinions, nothing that answers differently
  # per Liquidsoap version.
  last_url = ref("")
  wanted   = ref(false)

  server.register(namespace=id,
                  "forget",
                  usage="forget",
                  fun (_) -> begin wanted := false "Done" end)

  server.register(namespace=id,
                  "restart",
                  usage="restart [url]",
                  fun (url) -> begin
                    if url != "" and url == !last_url and !wanted then
                      log("#{id}: already assigned to #{url}, not restarting")
                      "Done"
                    else
                      if url != "" then
                        last_url := url
                        wanted := true
                        log(string_of(server.execute("#{id}.url #{url}")))
                      end
                      log(string_of(server.execute("#{id}.stop")))
                      add_timeout(0.5,
                        { if stopped() then
                            log(string_of(server.execute("#{id}.start"))) ;
                            (-1.)
                          else 0.5 end})
                      "Done"
                    end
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

  # Setting conservative=true would mess with the delayed switch below
%ifversion >= 2.3
  # conservative= was removed in 2.3
  cross(duration=cross_d,crosser,source)
%else
  cross(duration=cross_d,conservative=false,crosser,source)
%endif

end

# Custom fallback between http and default source with fading of
# beginning and end of HTTP stream.
# It does not take potential URL changes into account, as long as
# they do not interrupt streaming (thanks to the HTTP buffer).
def http_fallback(~http_input_id,~http,~default)

  id = http_input_id

  # We use a custom switching predicate to trigger switching (and thus,
  # transitions) before the end of a track (rather, end of HTTP stream).
  # It is complexified because we don't want to trigger switching when
  # HTTP disconnects for just an instant, when changing URL: for that
  # we use gracetime below.

  def gracetime(~delay=3.,f)
    last_true = ref(0.)
    { if f() then
        last_true := time()
        true
      else
        time() < !last_true+delay
      end }
  end

  def connected()
    status = list.hd(server.execute("#{id}.status"), default="")
    not(list.mem(status,["polling","stopped"]))
  end
  connected = gracetime(connected)

  def to_live(a,b) =
    log("TRANSITION to live")
    add(normalize=false,
        [fade.in(b),fade.out(a)])
  end
  def to_static(a,b) =
    log("TRANSITION to static")
    sequence([fade.out(a),fade.in(b)])
  end

  # ORIGIN OF THE 2.3.x SESSION CRASH (registered canary:
  # test_relay_outage_sequence_keeps_the_engine_alive; full analysis in
  # this PR's description). The predicate above polled
  # server.execute("<http_input_id>.status") — a command that exists
  # only when the http input is instantiated, and THIS LINE OF SCRIPT
  # SHIPS IT COMMENTED OUT. An unknown command answers empty, which
  # connected() read as connected=true; with the relay lane and the
  # default lane being the SAME source (callers pass l twice), the
  # switch then toggled branches in time with the chain's own
  # track-to-track readiness, crossing every toggle through
  # to_live's add([fade.in(l), fade.out(l)]). add() pulls every child
  # every frame — on frames where l is briefly not ready that is an
  # illegal get: silent double-fade wobble on old engines, a fatal
  # Source.Unavailable clock abort on 2.3.x.
  #
  # While the relay input is absent, the lane is PINNED off: no
  # predicate evaluation, no toggling, no transition races — and the
  # switch keeps providing the exact infallibility shield
  # add(normalize=false, !sources) requires, unchanged on every
  # supported engine. #3427 reintroduces the http input; it restores
  # the live predicate as part of wiring the relay for real.
  switch(
    track_sensitive=false,
    transitions=[to_live,to_static],
    [({false}, http),
     ({true},default)])

end

%ifversion >= 2.4
# One fade envelope over the liq_fade_in/out annotations. Required from 2.4,
# where chaining fade.in + fade.out on the same source mutes it (measured:
# mean -91 dB out of a prepared track; either operator alone is audible).
def track_fade_envelope(~id, s)
  fade_in = ref(0.)
  fade_out = ref(0.)

  def clamp_fade(v)
    if v < 0. then 0.
    elsif v > 30. then 30.
    else v end
  end

  def update_fades(m)
    fin = m["liq_fade_in"]
    fout = m["liq_fade_out"]
    fade_in :=
      if fin == "" then !fade_in
      else clamp_fade(float_of_string(default=!fade_in, fin)) end
    fade_out :=
      if fout == "" then !fade_out
      else clamp_fade(float_of_string(default=!fade_out, fout)) end
    m
  end

  s = metadata.map(update_fades, s)

  def gain()
    elapsed = source.elapsed(s)
    remaining = source.remaining(s)

    in_gain =
      if (!fade_in) <= 0. then 1.
      elsif elapsed <= 0. then 0.
      elsif elapsed >= !fade_in then 1.
      else elapsed / !fade_in end

    out_gain =
      if (!fade_out) <= 0. then 1.
      elsif remaining <= 0. then 1.
      elsif remaining >= !fade_out then 1.
      else remaining / !fade_out end

    if in_gain < out_gain then in_gain else out_gain end
  end

  amplify(id=id, override=null, gain, s)
end
%endif
