# Progress

**State on 24 December 2026:** the app is complete and tested locally. It is not online yet.

## Done
- Link recognition, extraction, egress guard, conversion, queue, expiry, open access with limits, owner controls, invitations
- Phone interface, Android share target, iPhone Shortcut steps, offline shell
- Live capability checks, breaker, owner Status page with pause switches
- Canary, promote and rollback logic, quarantine, daily workflow, optional Claude repair
- `setup.sh`, which does the whole first deployment

## Next, in order
1. Owner: approve the Fly login, then `./setup.sh`. `gh auth login` and `./setup.sh` again turns on the daily checks
2. Read the first Daily run. Write the server's real results into TESTING.md
3. Owner: try it on a real iPhone and Android phone in Chrome and Brave
4. Confirm the first scheduled run happened (03:17 Malaysia time)

## Activation
| Thing | Committed | Enabled | Ran by hand | Ran on schedule |
| --- | --- | --- | --- | --- |
| CI tests and image build | yes | yes | yes, passing | n/a |
| Deploy from CI | yes | no | no | n/a |
| Daily check and update | yes | no | logic only, on this Mac | no |
| Claude repair | yes | no | no | no |
