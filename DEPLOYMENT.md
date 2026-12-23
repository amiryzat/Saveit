# Deployment

## First time
```sh
brew install flyctl gh
flyctl auth login      # Fly asks for a card before it allows apps
gh auth login
./setup.sh
```
`setup.sh` picks a free app name, creates the production app and its canary, sets the secrets, deploys both, creates a **private** GitHub repository, stores the deploy token there, turns the daily schedule on and starts the first check. It asks for one thing: the password you will sign in with.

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
| `OWNER_PASSWORD` | Fly secret | Your sign-in. Changing it signs out all your devices |
| `MAINT_TOKEN` | Fly secret on both apps, GitHub secret | Lets GitHub run checks |
| `FLY_API_TOKEN` | GitHub secret | Deploys. Expires after a year |
| `CLAUDE_CODE_OAUTH_TOKEN` | GitHub secret | Optional repairs |
| `SAVEIT_URL`, `CANARY_URL`, `DEPLOY_ENABLED`, `AUTO_UPDATE`, `CLAUDE_REPAIR` | GitHub variables | Addresses and switches |

Limits, with defaults, are in `saveit/config.py`: 10 links and 30 items a batch, 1 GB a file, 3.5 GB stored, 200 items and 10 GB a day, two transfers and one conversion at a time, files kept one hour (`FILE_TTL_S`). Set any of them under `[env]` in `fly.toml`.

## Invite someone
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

## Cost
Rates from [Fly's pricing page](https://fly.io/docs/about/pricing/), December 2026. Estimates, not quotes. The machine rate is worked out from the listed 2 GB price and the Singapore difference.

| Each month | Personal | Heavy |
| --- | --- | --- |
| Assumes | awake about 3 hours a day, 20 GB saved | always awake, 200 GB saved |
| Machine, 2 shared CPUs, 1 GB | about $1.20 | about $9.40 |
| Volume, 5 GB | $0.75 | $0.75 |
| Data out from Singapore, $0.04 a GB | $0.80 | $8.00 |
| Canary and stopped storage | about $0.40 | about $0.40 |
| **Total** | **about $3** | **about $19** |

Fly's plan with a card on file includes $5 of usage a month, so personal use may cost nothing. GitHub Actions uses roughly 5 to 10 minutes a day from the 2,000 free minutes private repositories get. Claude repairs use your existing plan and only on broken days. Fly has no hard spending cap, so set a billing alert there. The daily byte limit and the idle shutdown are the real brakes.
