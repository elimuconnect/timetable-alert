# Class Alert app

## Run the app

### uv

Run as a desktop app:

```bash
uv run flet run
```

Run as a web app:

```bash
uv run flet run --web
```

For more details on running the app, refer to the [Getting Started Guide](https://docs.flet.dev/).

## Build the app

### Android

```bash
flet build apk -v
```

For more details on building and signing `.apk` or `.aab`, refer to the [Android Packaging Guide](https://docs.flet.dev/publish/android/).

Notifications use `flet-notifications`. Scheduled reminders persist on Android,
iOS, macOS, and Windows. Linux and web use foreground timers because those
platforms do not support persisted scheduled notifications. Windows delivers
weekly calendar reminders once, so the app re-arms them when it is opened from
the notification or resumed. On Android,
full-screen presentation depends on notification-channel settings and the
device's full-screen-intent access; Android may show a heads-up notification
instead. Android notifications use the bundled `alarmsound.mp3`; an optional
sound uploaded in Settings plays through `flet-audio` when the alarm popup opens.
Uploaded sounds and the light/dark/system appearance choice are saved in
`settings.json`. Android notification channels cannot read arbitrary files from
the app's private storage, so the uploaded sound is played by the app at popup
time while the system notification uses its configured channel sound.

