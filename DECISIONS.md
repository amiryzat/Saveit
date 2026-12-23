# Decisions

Each entry: what, why, and what would change it. Checked December 2026.

1. **Not Vercel, not even for the page.** Its [acceptable use policy](https://vercel.com/legal/acceptable-use-policy) lists "Scrape, proxy, act as a VPN, or host media for hot-linking" as prohibited. Splitting the page from the worker would only hide the purpose. *Changes if:* the policy does.
2. **Fly.io.** Runs the container, sleeps when idle and wakes on a request, has a Singapore region, and its small usage allowance may cover personal use. Its [policy](https://fly.io/legal/acceptable-use-policy/) bans "Copyright violations (bots, torrents, mirrors)". A private tool for media you may keep is a different thing, but Fly has the final say. If in doubt, ask abuse@fly.io first. Railway's policy bars scrapers that break other sites' terms, which is a closer call.
3. **One process, SQLite, a volume.** Instead of Supabase, R2 and a separate worker. One person's queue needs no network database, and private files on a volume with signed, range-capable links do what a private bucket would. Fewer accounts, secrets and bills. *Changes if:* more than one machine is needed. Then add leases and object storage.
4. **Heavy work in child processes.** Isolation, hard limits and instant cancel, without a second service.
5. **One egress proxy instead of checks in each fetcher.** yt-dlp, gallery-dl and curl-impersonate each follow redirects their own way. A single choke point covers all of them, including DNS rebinding.
6. **yt-dlp for Instagram, YouTube, TikTok video and streams. gallery-dl for X and TikTok photos.** From live tests: gallery-dl gets 401 from Instagram without a login, yt-dlp ignores photos on X. gallery-dl also gives X items in post order.
7. **Compatible MP4 is the default.** Best available can be AV1 or VP9, which Photos on an iPhone may refuse. The app says so when Best is higher. Best prefers AAC sound over Opus for the same reason.
8. **No login by default. Stories need one.** Instagram returns Stories only to signed-in accounts, and has no official API for other people's Stories. An optional account file is supported, used only when a source demands sign-in, never for public links. It risks that account, so use a spare one. See DEPLOYMENT.md.
9. **YouTube works technically, but its terms restrict downloading.** Use it for your own or licensed videos. If YouTube asks for a human check, which is common from cloud servers, the app stops and points to YouTube Studio and Import.
10. **No framework or build step for the page.** About 400 lines of JavaScript. Nothing to upgrade, and the policy can forbid inline code entirely.
11. **Two-day wait before taking new extractor releases,** waived when something is broken. Lets others find a bad release first.
12. **Claude is the last step, not the first.** Checks, updates and rollback are plain code. Claude runs only if something is reproducibly broken and an update did not fix it, with no deployment secrets, and can only open a draft pull request.
