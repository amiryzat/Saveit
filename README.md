# Saveit

A web app for your phone. Share or paste links from Instagram, TikTok, YouTube or X, pick the photos and videos you want, and save the real files. Anyone with the address can use it, with no account. Each visitor sees only their own files.

- **Use it:** paste links, tap **Show media**, tap frames to drop them, tap **Get**. You can lock the phone while it works.
- **On iPhone:** **Save all to Photos** opens the share sheet. Pick Save Image or Save Video there.
- **On Android:** files download directly, one by one or as a ZIP.
- Files are deleted 30 minutes after they are ready.

Save only what is yours or what you have permission to keep.

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and ffmpeg.

```sh
cp .env.example .env
uv run --env-file .env python -m saveit     # http://localhost:8080
uv run pytest -q -n 4                       # all tests
```

## Put it online

```sh
brew install flyctl gh
flyctl auth login && gh auth login
./setup.sh
```

[DEPLOYMENT.md](DEPLOYMENT.md) explains what that creates and what it costs.

## iPhone share sheet

Open Saveit in Chrome, Brave or Safari, tap the browser's Share button, then **Add to Home Screen**. To send links straight from other apps, make a shortcut once:

1. In Shortcuts, make a new shortcut named **Saveit**. In its details, turn on **Show in Share Sheet** and accept **URLs** and **Text**.
2. Add **Get URLs from Input**.
3. Add **Combine Text**, with **New Lines**.
4. Add **URL Encode**.
5. Add **Text**. Type `https://YOUR-APP.fly.dev/#u=` and insert the encoded text right after it.
6. Add **Open URLs**.

The Status page in the app shows these steps with your real address filled in. The part after `#` never reaches a server, and the app clears it at once.

The shortcut opens your default browser. Safari, Chrome, Brave and the Home Screen app each keep their own list of recent files.

## Android share sheet

In Chrome, open Saveit, then the menu, then **Install app**. Saveit then appears when you share a link. Do the same in Brave. If it doesn't show up in the share list there, install it from Chrome instead, or paste the link.

## More

[PRD](PRD.md), [architecture](ARCHITECTURE.md), [decisions](DECISIONS.md), [testing evidence](TESTING.md), [deployment](DEPLOYMENT.md), [maintenance](MAINTENANCE.md), [progress](PROGRESS.md), [roadmap](ROADMAP.md)
