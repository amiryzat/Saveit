# Deployment

## First time
```sh
brew install flyctl gh
flyctl auth login      # Fly asks for a card before it allows apps
gh auth login
./setup.sh
```
`setup.sh` picks a free app name, creates the production app and its canary, sets the secrets, deploys both, stores the deploy token in this GitHub repository, turns the daily schedule on and starts the first check. It prints the address and saves your owner password in `data/owner-password.txt`. With only the Fly login it still puts the app online, without the daily checks.

## After that
Push to `main`. CI runs the suite inside the production image, then the canary, then production, with automatic rollback.

By hand: `python3 maint/release.py ship` with `SAVEIT_URL`, `CANARY_URL` and `MAINT_TOKEN` set.

**Roll back by hand**
```sh
flyctl releases --image -a APP
flyctl deploy -c fly.toml --image registry.fly.io/APP-canary:LABEL --ha=false
```
Database changes are additive, so older versions open the same data.

## Settings
| Name | Where | What |
| --- | --- | --- |
| `OWNER_PASSWORD` | Fly secret | Your controls on the Status page. `setup.sh` makes one and saves it in `data/owner-password.txt` on your computer. Visitors never need it |
| `MAINT_TOKEN` | Fly secret on both apps, GitHub secret | Lets GitHub run checks |
| `FLY_API_TOKEN` | GitHub secret | Deploys. Expires after a year |
| `CLAUDE_CODE_OAUTH_TOKEN` | GitHub secret | Optional repairs |
| `SAVEIT_URL`, `CANARY_URL`, `DEPLOY_ENABLED`, `AUTO_UPDATE`, `CLAUDE_REPAIR` | GitHub variables | Addresses and switches |

Limits, with defaults, are in `saveit/config.py`: 10 links and 30 items a batch, 1 GB a file, 3.5 GB stored, 200 items and 10 GB a day, two transfers and one conversion at a time, files kept 30 minutes (`FILE_TTL_S`). Set any of them under `[env]` in `fly.toml`.

## Who can use it
Anyone with the address. Limits for visitors, all settable under `[env]` in `fly.toml`:

| Setting | Default | Limits |
| --- | --- | --- |
| `GUEST_ITEMS`, `GUEST_MB` | 40, 1500 | one visitor, per day |
| `GUEST_FILE_MB` | 500 | one file |
| `NET_ITEMS`, `NET_MB` | 200, 4000 | one network, per day |
| `NET_BURST` | 15 | new batches from one network in ten minutes |
| `DAILY_OUT_MB` | 2048 | everything all visitors download in a day |
| `FREE_BUDGET_USD` | 4 | the whole app, per month |

`OPEN_ACCESS = "0"` closes it to invited people only.

## Invite someone (higher limits, or when closed)
```sh
flyctl ssh console -a APP -C "setpriv --reuid=app --regid=app --clear-groups python -m saveit add NAME 30"
flyctl ssh console -a APP -C "setpriv --reuid=app --regid=app --clear-groups python -m saveit remove NAME"
```
The first prints their password once. 30 is their daily item limit. They see only their own files and never the owner controls. The app must be awake, so open it first.

## Instagram Stories (optional)
Instagram shows Stories only to signed-in accounts. You can give the app one. This uses that account in a way Instagram may not allow, and it could be limited or locked, so use a spare account, never your main one. It sees only what that account may see.

Export that account's cookies in Netscape format to a file on your computer, then:
```sh
flyctl ssh sftp shell -a APP
  put instagram.txt /data/cookies/instagram.txt
```
Restart the app so the file gets the right owner, then delete the local copy. Never paste cookies into a chat, issue or commit. To disconnect, delete the file.

## Cost: built to stay at $0
[Fly's Free plan](https://fly.io/docs/about/free-trial/) (checked December 2026) covers $5 of usage a month once a card is on the account. Without a card there is a one-time $1 that expires after 7 days, and nothing can be charged. Past $5, Fly bills the whole month from the first cent, so the app must never get there.

`FREE_BUDGET_USD = "4"` in `fly.toml` does that. Saveit adds up its own awake time, data sent and storage at slightly rounded-up rates. At $4 it stops taking links and serving files until the 1st, and goes back to sleep right after any visit. The Status page shows the running figure to the owner.

What $4 buys each month, roughly: storage $1.20, then about 190 hours awake or 60 GB sent, or a mix.

This is the app's own estimate, not Fly's meter, and Fly has no hard cap. Set a $4 spend alert on Fly's Billing page as a second line of defence. GitHub Actions is free for public repositories.
