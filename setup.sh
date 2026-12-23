#!/usr/bin/env bash
# First deployment, start to finish. Run it once, after `flyctl auth login` and `gh auth login`.
# It creates two Fly apps, a private GitHub repository, the secrets and the daily schedule. Secrets are never printed.
set -euo pipefail
cd "$(dirname "$0")"
for c in flyctl gh git curl openssl; do command -v "$c" >/dev/null || { echo "Missing: $c   (brew install flyctl gh)"; exit 1; }; done
flyctl auth whoami >/dev/null || { echo "Run: flyctl auth login"; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "Run: gh auth login"; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "Commit your changes first."; exit 1; }

app=$(sed -n 's/^app = "\(.*\)"/\1/p' fly.toml)
if [ "$app" = saveit-prod ]; then
  app="saveit-$(openssl rand -hex 3)"
  sed -i.bak "s/^app = .*/app = \"$app\"/" fly.toml
  sed -i.bak "s/^app = .*/app = \"$app-canary\"/" fly.staging.toml
  rm -f fly.toml.bak fly.staging.toml.bak
fi
org=${FLY_ORG:-personal}
while :; do
  read -rsp "Choose your Saveit password (12 or more characters): " pw; echo
  [ ${#pw} -ge 12 ] && break; echo "Too short."
done
token=$(openssl rand -hex 32)
for a in "$app" "$app-canary"; do
  flyctl status -a "$a" >/dev/null 2>&1 || flyctl apps create "$a" --org "$org"
done
printf 'OWNER_PASSWORD=%s\nMAINT_TOKEN=%s\n' "$pw" "$token" | flyctl secrets import --stage -a "$app"
printf 'MAINT_TOKEN=%s\n' "$token" | flyctl secrets import --stage -a "$app-canary"
flyctl deploy -c fly.staging.toml --remote-only --ha=false --yes
flyctl deploy -c fly.toml --remote-only --ha=false --yes

git add fly.toml fly.staging.toml
git diff --cached --quiet || git commit -qm "Name the Fly apps"
git remote get-url origin >/dev/null 2>&1 || gh repo create "$app" --private --source . --remote origin
repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
[ "$(gh repo view --json visibility --jq .visibility)" = PRIVATE ] || { echo "The repository must be private."; exit 1; }
flyctl tokens create org --org "$org" --name saveit-actions --expiry 8760h | tail -1 | gh secret set FLY_API_TOKEN --repo "$repo"
printf %s "$token" | gh secret set MAINT_TOKEN --repo "$repo"
gh variable set SAVEIT_URL --repo "$repo" --body "https://$app.fly.dev"
gh variable set CANARY_URL --repo "$repo" --body "https://$app-canary.fly.dev"
gh variable set DEPLOY_ENABLED --repo "$repo" --body true
gh api -X PUT "repos/$repo/actions/permissions/workflow" -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true
git push -u origin main
sleep 5
gh workflow run Daily --repo "$repo"

echo "Live at https://$app.fly.dev   Sign in as: owner"
echo "The first daily check is running: gh run list --workflow Daily"
echo "Optional Claude repairs: claude setup-token, then"
echo "  gh secret set CLAUDE_CODE_OAUTH_TOKEN && gh variable set CLAUDE_REPAIR --body true"
