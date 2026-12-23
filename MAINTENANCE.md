# Maintenance

## Every day at 03:17 Malaysia time (19:17 UTC the day before)
`.github/workflows/daily.yml`:

1. **Check.** Wakes the app, which downloads one real sample per feature from its own network, inspects the bytes and deletes them. A second run on the same day does nothing.
2. **Candidate.** Looks for newer yt-dlp or gallery-dl on PyPI. New releases wait two days, unless something is broken. The full test suite runs in the production image, in a job with no secrets.
3. **Update.** Canary first, then production, with the same live checks each time. Production rolls back by itself if any check gets worse. A version that caused harm is quarantined in `maint/state.json`.
4. **Repair.** Only if something is still broken and `CLAUDE_REPAIR` is on. Claude follows `maint/repair.md` and opens a draft pull request. You review and merge.

Healthy days use no Claude at all. If Claude's token is missing or out of quota, only step 4 is affected.

## How you hear about it
One GitHub issue, "Saveit needs attention", opened once, updated if the problem changes, closed on recovery. GitHub emails you. The app separately shows **Status: check overdue** if no daily check finished for 30 hours, which catches GitHub itself being off or late.

Between checks, three different links failing the same way within 30 minutes pauses that feature for 15 minutes and starts a targeted recheck. One person's bad link never does.

## Controls
| Want to | Do |
| --- | --- |
| See status, versions, failures | Status page in the app |
| Run a check now | Status page, or `gh workflow run Daily` |
| Take new extractor releases now | `gh workflow run Daily -f force_update=true` |
| Stop automatic updates | `gh variable set AUTO_UPDATE --body false` |
| Pin a version | Stop updates, then `uv lock --upgrade-package yt-dlp==VERSION`, commit, push |
| Stop all deploys and checks | `gh variable set DEPLOY_ENABLED --body false` |
| Stop new jobs or conversions | Switches on the Status page |
| Turn on Claude repairs | `claude setup-token`, `gh secret set CLAUDE_CODE_OAUTH_TOKEN`, `gh variable set CLAUDE_REPAIR --body true` |

GitHub turns off schedules in public repositories after 60 days without activity. This one is public. Version updates count as activity, and if the schedule still stops, the overdue notice shows it. Turn it back on with `gh workflow enable Daily`.

## When something breaks
- **One feature "Failing now":** wait for the next update, or force one. Then read the draft pull request, if any.
- **Everything fails from the server but works at home:** the source is blocking the server's address. That is not a code bug. Retry later or change region.
- **`bot_check` on YouTube:** expected from cloud servers. Not something to work around.
- **`connection_refused` on Stories:** replace the account file (DEPLOYMENT.md).

## Samples
`maint/probes.json` uses public posts from official or long-standing accounts. Replace them with your own posts when you can. Rows without a link show "Not tested" and are never counted as working. Story samples expire in 24 hours, so test Stories by hand.
