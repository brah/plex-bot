# Changelog

What changed in each release, newest first. Releases are also on
[GitHub](https://github.com/brah/plex-bot/releases), with Docker images at `ghcr.io/brah/plex-bot`.

## Unreleased

### Bug fixes

- `/plex recommend` no longer shows the favourite genres of someone hidden with `/plexadmin ignore`, unless they run it themselves.
- A multi-line message sent when stopping a stream can no longer add fake entries to `/plexadmin logs`.
- The bot no longer stops responding while `/plex hot` counts a long play history.
- `/plex wrapped` no longer holds on to memory after its saved year expires.
- `/plexadmin` commands and `/plex help` no longer fail when `discord.admin_ids` or `discord.stream_manager_ids` is a single ID without brackets.
- Typing a user's name no longer sends Tautulli a request per keystroke while it's down.

### Changes

- PlexBot no longer starts when `discord.server_id` isn't a number; fix it, or leave it blank to register commands globally.
- Several open `/plex chart` messages now share one copy of the play history instead of keeping a copy each.
- Backups of your settings, rotated logs and `.env` files are excluded from Docker images you build yourself.

## 1.7.1 - 2026-12-22

### Bug fixes

- `/plex wrapped` no longer leaves a poster blank when the title is still in Plex.
- The bot no longer takes up to 30 seconds to come online when Tautulli is unreachable.

### Changes

- `/plex wrapped` posts your own year in the channel; someone else's is still shown only to you, with **Share**.
- `/plex chart`, `/plex hot` and `/plex wrapped` are at least twice as fast with a long play history.
- Replies with posters appear sooner, because the images are much smaller.
- `/plex stats`, `/plex upcoming` and **Refresh** on `/plex downloading` respond faster, as does `/plex history` on older Tautulli versions.

## 1.7.0 - 2026-12-22

### New features

- `/plexadmin roles` picks the top-watcher roles in Discord, instead of their IDs in your settings.
- Top-watcher roles can go to just one or two of the top three places; before, none were handed out unless all three were set.
- Top-watcher roles move to the new top three once a day, without anyone running `/plex top`.
- `discord.top_role_days` sets how many days of watching decide the top-watcher roles, and `/plex top`'s default (7).
- `ghcr.io/brah/plex-bot:dev`, a Docker image of `main` for trying changes before they're released.

### Bug fixes

- Music plays no longer put artists into `/plex hot`'s Trending list, Most active list or Explorer award.
- `/plex watchers` no longer shows an ignored user under Last seen when nobody is watching.
- `/plexadmin unlink` finds a Plex user in any letter case, or by their Plex or Discord name, like `/plexadmin link` and `/plexadmin ignore`.
- `/plex movie` and `/plex tv` title suggestions list both copies when two editions share a title and year.

### Changes

- `/plex downloading` needs `qbittorrent.ip` (`PLEXBOT_QBITTORRENT_IP`) set; it is blank unless set instead of trying `localhost`.
- `/plex wrapped` reuses a year's play history across back-to-back runs instead of reading it from Tautulli every time.

## 1.6.2 - 2026-11-24

### Security

- Patch [GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2) - Update the Docker image to Python 3.15.2 to stop its pip trusting compromised eMudhra CA certificates, as it has since 1.5.0.

## 1.6.1 - 2026-11-24

### Bug fixes

- A blank `tautulli.apikey`, `tautulli.ip` or `core.token` in config.json stops the bot at startup with a message naming the setting, instead of every command saying Tautulli is down.
- While Tautulli is down, the library list waits 5 minutes between update attempts instead of trying (and logging an error) on every keystroke in a title search. `/plexadmin cache`'s Refresh now still tries at once.
- `/plex hot` and `/plex wrapped` work even if `/plex chart` couldn't load.
- `/plex hot` shows newly added TV under New and watched and First to check out, not just movies.
- `/plex stats` with `days` over 365 no longer stalls the bot when you open its Activity page, which now shows the last year.
- A movie or TV library Plex is slow to list no longer vanishes from `/plex random` and title suggestions until the next update.
- Titles removed from Plex no longer fill `/plexadmin logs level:Error`.
- `/plex watchers` no longer counts ignored users' streams in its bandwidth.
- A config.json section that isn't `{...}`, such as `"sonarr": null`, stops the bot with a message naming it, instead of a crash loop.

### Changes

- `/plex chart` goes back at most a year (`days` up to 365), since a chart keeps every play in its window in memory for its 10 minutes.
- Refresh now under `/plexadmin cache` has Tautulli re-read your movie and TV libraries from Plex, so titles Tautulli hadn't listed turn up. Run Calculate Total File Sizes in Tautulli afterwards to get TV sizes back.

## 1.6.0 - 2026-10-29

### New features

- `/plex wrapped`: your year on Plex as a story of slides, with a card to share in the channel.

## 1.5.0 - 2026-10-28

### New features

- `/plex hot` hands out awards: most rewatched movie, night owl, longest day and explorer.

### Bug fixes

- Settings written in quotes in config.json, like `"use_https": "false"` or `"update_interval": "3600"`, work instead of breaking the bot.
- `/plex hot` and `/plex chart` no longer give different play counts for the same number of days.
- A name typed into `/plex history` or `/plex chart` finds the person with that Plex name, not someone whose Discord name matches it.
- A movie stopped and resumed counts as one play, not several, even with Tautulli's "Group play history" turned off.

### Changes

- The bot's status asks Tautulli for streams every 2 minutes while something plays and every 10 minutes while nothing does, instead of every 15 seconds.
- `/plex shows` is gone. `/plex top` and the Users page of `/plex stats` still rank watchers.
- `/plexadmin link` and `/plexadmin ignore` find a Plex user by their Discord name too, as `/plex history` does.

## 1.4.0 - 2026-10-23

### New features

- `/plex upcoming` can read Sonarr's calendar: every episode, on the day it airs in your timezone, with the downloaded ones marked. Set `sonarr.url` and `sonarr.apikey` ([how](https://github.com/brah/plex-bot#configuration)).
- `/plex upcoming` lists movies coming out this week that Radarr is monitoring and hasn't downloaded yet. Set `radarr.url` and `radarr.apikey`.

## 1.3.1 - 2026-10-22

### Security

- Patch 28 Pillow advisories ([list](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html)) - Update Pillow to 13.0.0 to fix crashes and memory bugs from crafted images.

## 1.3.0 - 2026-10-22

### New features

- Movie and TV cards get a **Trailer** button and **More like this** from your library.
- Show cards say when the next episode airs.
- `/plex upcoming`: new episodes this week for shows on the server.
- These need a TMDB API key in `tmdb.apikey` ([how](https://github.com/brah/plex-bot#configuration)).

### Security

- Patch [GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2) - Update certifi to 2026.10.19 and the Docker image to Python 3.14.9 to distrust compromised eMudhra CA certificates.

### Bug fixes

- New titles no longer drop out of suggestions and `/plex random` for a day after a Tautulli outage.
- `/plex status` shows TV and music sizes as soon as Tautulli calculates them.
- Lower memory use on long `/plex chart` windows.

### Changes

- Python installs: upgrade pip to 26.2.2 before updating ([how](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)).
- Charts use `ui.plex_embed_color`; the `colors` settings are removed.

## 1.2.1 - 2026-10-22

### Bug fixes

- A title deleted from Plex no longer shows "Couldn't reach Tautulli": `/plex random` picks another, and lookups say it's gone.
- **Refresh now** on `/plexadmin cache` drops deleted titles, and says when the refresh failed.

## 1.2.0 - 2026-10-20

### New features

- `/plex status` shows the Plex logo before the server version. The bot adds it to its own emojis on first start.

### Bug fixes

- Stopping the bot, for example with `docker stop`, no longer logs "Unclosed client session" errors.

### Changes

- Copies cloned before 18 October 2026 can't `git pull`: run
  `git fetch origin && git reset --hard origin/main` once.
- The README covers [moving from a Python install to Docker](https://github.com/brah/plex-bot#docker-compose).
- No PyNaCl warning at startup, and the HTTPS warning only shows for a Tautulli on the internet.

## 1.1.0 - 2026-10-20

### New features

- `/plex downloading` works even if qBittorrent auth is turned off/bypassed on LAN: leave `qbittorrent.username` and `password` blank.

### Bug fixes

- Device names and titles show as written on `/plex watchers`, even with characters Discord reads
  as formatting, and a device name can no longer turn into a link.
- Picking someone from the suggestions on `/plex history` and `/plex chart` always shows that
  person, even when another viewer's Discord name is the same as their Plex username.
- `/plex chart` counts whole days, today included, so its play count matches what the bars add up to.
- Title suggestions on `/plex movie` and `/plex tv` pick up new titles on their own, instead of
  only after someone runs `/plex random` or `/plex recommend`.
- **Refresh now** under `/plexadmin cache` always re-reads every title, even when a refresh was
  already running.
- `/plex hot`, `/plex chart` and `/plex recommend` no longer count a play twice when it ends while
  the bot is reading the history.

### Changes

- A Tautulli outage logs one error when it starts and one line when it ends, instead of errors
  every 15 seconds.
- Titles that Tautulli still lists after they're removed from Plex are asked about once a day
  instead of on every refresh, so they no longer fill the log with errors.
- The first fill of the media cache, and **Refresh now**, are several times faster.
- `/plex top` only changes the top-watcher roles of people whose rank changed.

## 1.0.0 - 2026-10-19

The first versioned release.

### New features

- The bot shows its version on `/plex status` and in its log, and logs when a newer release is out.

### Changes

- Docker Compose runs the published image, `ghcr.io/brah/plex-bot`, instead of building one. In
  the folder you run the bot from, `git pull` (or, if you've edited `docker-compose.yml`, replace
  `build: .` with `image: ghcr.io/brah/plex-bot:latest` yourself), then run
  `docker compose pull && docker compose up -d`. Keep using that folder: one set up elsewhere
  starts with an empty data volume, without your user links.
- systemd: the bot starts with `python -m plexbot`. Match `ExecStart=` and `WorkingDirectory=` to
  [`deploy/plexbot.service`](https://github.com/brah/plex-bot/blob/main/deploy/plexbot.service).
