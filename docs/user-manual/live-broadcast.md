---
title: Broadcasting live
---

## MIXXX

[Mixxx](https://www.mixxx.org) is a cross-platform Open Source application for DJs.

Installed on a desktop or laptop computer, Mixxx complements your LibreTime server to provide a complete system
for both live and scheduled broadcasting. Although Mixxx has many features designed for dance music DJs
that require beat matching and pitch independent time stretching, the program can be used for any kind of
manually triggered broadcast playout, including live speech shows such as news or current affairs.

Mixxx supports a wide variety of popular hardware control surfaces, which can be connected to your
computer using a USB cable. A control surface might replace or augment an analogue mixer in your studio,
depending on your live mixing and playout requirements.

Mixxx 1.9.0 or later includes a live streaming client which, like LibreTime, is compatible with the Icecast
and SHOUTcast media servers. This feature can also be used to stream from Mixxx directly into LibreTime,
using either the **Show Source** or **Master Source**.

To configure Mixxx for streaming into LibreTime, click **Options**, **Preferences**, then
**Live Broadcasting** on the main Mixxx menu. For server **Type**, select the default of **Icecast 2**.
For **Host**, **Mount**, **Port**, **Login** and **Password**, use the **Input Stream Settings**
configured in the LibreTime **Streams** page, on LibreTime's **System** menu.

## B.U.T.T. (Broadcast Using This Tool)

<iframe
   width="560"
   height="315"
   src="https://www.youtube-nocookie.com/embed/4GLsU9hPTtM"
   frameborder="0"
   allow="accelerometer; autoplay; encrypted-media; gyroscope; picture-in-picture"
   allowfullscreen
></iframe>

### Setup

1. Download and install [BUTT](https://danielnoethen.de/) for your OS.
   _Note: be sure you have butt version 0.1.17 or newer installed_
2. Open up BUTT
3. Click **settings**
4. Under **Main** > **Server** click **ADD**
   - Type LibreTime (or your station) under Name
   - Click the radio button next to **IceCast** under Type
   - Type your stations URL (webpage address) under **Address**:
   - Type **8002** under **Port**:
   - Type your DJ login password under **Password**
   - Type **/show** under IceCast mountpoint:
   - Type your dj login under **IceCast user:**
5. Click **ADD**
6. Still in settings click, **Audio** and select your audio input device under
   **Audio Device**

### Show time

1. When its almost your show time go to your LibreTime page and look at the time in the top right when your show starts go to Butt.
2. Click the white Play button (third button in the middle).
3. If it says connecting... and then stream time with a counter- congratulations, your are connected.
4. Go to the LibreTime page and at the top right under Source Streams the
   tab besides Show Source is to the left and Orange - if it's and Current
   shows Live Show you are connected.
5. If it's gray, click on the **Show Source** switch to the right of it and it
   will toggle your show on and you will be broadcasting. _Note: whether auto
   connect is turned on is a station specific setting so it could work either way_

### Recording your show

You can record your show under butt by clicking the red circle record button on
the left. It will save a mp3 based upon the date and time in your home/user
directory by default.

Everything should now be working and you can broadcast for your entire time
slot. If you choose to stop streaming before it's over click the white square
**Stop** button to disconnect. Then go to the LibreTime page and if the Show
Source didn't automatically disconnect you can click it to the right and it
should turn gray.

## Hearing the show without hearing yourself: the Program Monitor

When you broadcast live into your show, everything you send goes straight to
your listeners. That raises one question you cannot answer from the main
stream: *is the show still playing behind me?* Listening to the public stream
while on air only plays your own voice back at you, seconds late.

The **Program Monitor** is a second, private listen stream for exactly this.
It carries the scheduled programme — playlists, blocks, scheduled web streams —
**before** live inputs are mixed in. Open it in a second browser tab, or point
a media player at it, and you hear what the station's automation is doing.
You never hear yourself in it. If you go silent, the monitor keeps playing
the schedule, so you know your feed — not the station — is the quiet one.

Turn it on under **Settings → Streams → Program Monitor**:

- **Program Monitor** — enables the private feed. Takes effect within
  seconds: enabling mounts the feed, disabling takes it down again, with no
  restart of the station.
- **Program Monitor Password** — a shared secret for the feed. LibreTime
  generates one the first time you save with the monitor enabled; set your
  own if you prefer. Anyone who knows the listen URL and this password can
  hear the feed, so share it with your hosts, not your listeners. To have
  Icecast enforce it, see the note below.
- **Program Monitor URL** — where the feed lives. The feed is announced to
  nothing: it is never published to directory services, and a ready-to-enable
  server-side mount block (see below) also hides it from the server's own
  index page and can require the password.

Typical host setup: your broadcasting software streams **into** LibreTime on
the Show Source credentials; the Program Monitor plays **out** in your
headphones, alongside your microphone. That is the same "mix-minus" arrangement
broadcast studios use on a hardware mixer — one bus for the programme, one for
the host, never your own voice coming back at you.

Because the monitor never contains live inputs, toggling the Show or Master
source does not disturb it. Listeners are unaffected in every case: they keep
receiving the normal stream, with your live show exactly as before.

!!! note "Enforcing the listen password in Icecast (optional)"
    The monitor mounts at `/program` and advertises itself to nothing, which
    for most stations is enough. The packaged Icecast configuration ships a
    commented block for this mount (uncomment to enable, then restart
    Icecast) which together:

    1. hide it from the server's index page, and
    2. require the password from every listener, via Icecast's standard
       htpasswd mechanism — one command creates the file, using the monitor
       password from the settings page:
       `htpasswd -c /etc/icecast2/program.passwd program`

    With it enabled, a browser will prompt for the monitor password before
    playing; media players take it in the URL
    (`http://program:PASSWORD@host:8000/program`).
