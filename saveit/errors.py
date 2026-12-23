"""One vocabulary of failures: code -> what the phone shows. Codes are the only failure detail that telemetry keeps."""
import re

MESSAGES = {
    "bad_link": ("That isn't a link this app can open.", "Copy the link again from the app's Share menu."),
    "needs_https": ("Only secure (https) links are accepted here.", "Look for an https version of the link."),
    "choose_item": ("This link points to an account or list, not one post.", "Open the exact post or Story and share that."),
    "highlight": ("This is a Story highlight, which holds many Stories.", "Open one Story in it and share that link."),
    "duplicate": ("Already in this batch.", ""),
    "login_required": ("The source only shows this to signed-in people.", "Save it in the official app, then use Import a file."),
    "connection_refused": ("The connected account was refused.", "Its sign-in has probably expired. Replace it, or use the official app and Import."),
    "private": ("This is private, so it can't be saved here.", "Ask the person who posted it for the file."),
    "gone": ("This has expired or been removed.", "If it was a Story, it is gone after 24 hours."),
    "unavailable": ("The source didn't return this post.", "It may be removed, private or limited to signed-in people. Open it in a private browser tab to check."),
    "geo": ("The source blocks this where the app is hosted.", "Save it in the official app, then use Import a file."),
    "drm": ("This is copy-protected and won't be saved.", ""),
    "live": ("This is a live broadcast.", "Try again once the replay is up."),
    "bot_check": ("The source asked for a human check, which this app won't get around.", "If it's your own video, download it from YouTube Studio and use Import a file."),
    "rate_limited": ("The source is limiting requests right now.", "Wait a few minutes, then retry."),
    "network": ("Couldn't reach the source.", "Retry in a moment."),
    "timeout": ("The source took too long.", "Retry in a moment."),
    "too_large": ("This is over the size limit.", "Pick a lower quality."),
    "too_long": ("This is over the length limit.", ""),
    "too_many": ("This has more items than one batch allows.", ""),
    "storage_full": ("Temporary storage is full.", "Delete a finished batch, then retry."),
    "quota": ("Today's limit is used up.", "It resets at midnight UTC."),
    "visitor_quota": ("You've reached today's limit.", "It resets at midnight UTC. This keeps the app free for everyone."),
    "site_quota": ("Saveit has reached its limit for today.", "It resets at midnight UTC. Please come back then."),
    "month_quota": ("Saveit has used up its free hosting for this month.", "It opens again on the 1st."),
    "slow_down": ("That's a lot of links at once.", "Wait a few minutes, then try again."),
    "unsupported": ("There's no photo or video here that this app can save.", "Try a direct link to the file."),
    "blocked_address": ("That address isn't allowed.", ""),
    "quality_changed": ("The quality you chose is no longer offered.", "Check the options and save again."),
    "sound_lost": ("This video arrived without its sound.", "Try again. Nothing was saved, so you won't get a silent copy by mistake."),
    "item_changed": ("The post changed since you opened it.", "Paste the link again."),
    "invalid_media": ("What came back wasn't a playable photo or video.", "Retry once. If it repeats, the source may be broken."),
    "convert_failed": ("The conversion failed.", "Choose Best available instead."),
    "paused": ("New jobs are paused by the owner.", ""),
    "convert_paused": ("Conversions are paused by the owner.", "Choose Best available instead."),
    "circuit_open": ("This source is failing right now, so it's paused.", "It is rechecked automatically. Try later."),
    "provider_changed": ("The source changed something and this stopped working.", "It will be checked and repaired. Try later."),
    "internal": ("Something went wrong in the app.", "Retry once."),
}

# Only these say "our extractor may be broken". Everything else is about the link, the account or the network.
PROVIDER_FAULT = {"provider_changed", "invalid_media"}
RETRYABLE = {"network", "timeout", "sound_lost"}

_RULES = [
    ("blocked_address", r"egress-blocked"),
    ("too_large", r"egress-budget|larger than max-filesize|file is larger|file too large|errno 27"),
    ("rate_limited", r"\b429\b|too many requests|rate.?limit|try again later|wait a few minutes"),
    ("bot_check", r"not a bot|captcha|blocked by network security|verify (that )?you|challenge required"),
    ("private", r"private (video|account|post)|is private|protected (tweet|post|account)|follow this account|members.only|join this channel"),
    ("live", r"live event|is live|will begin|premieres in|livestream"),
    ("drm", r"\bdrm\b"),
    ("geo", r"not (made this video )?available in your (country|region|location)|geo.?restrict"),
    ("login_required", r"log.?in|logged.in|sign.?in|authenticat|cookies|\b401\b|age.restrict|confirm your age"),
    ("gone", r"\b404\b|\b410\b|removed|deleted|no longer available|does ?n.t exist|not found|has expired|terminated"),
    ("unavailable", r"unavailable|not available|unreachable|empty media response"),
    ("timeout", r"timed? ?out"),
    ("network", r"resolve host|name resolution|connection (refused|reset|aborted)|\b50[0234]\b|proxy|network|incomplete|bytes read|curl: \("),
    ("unsupported", r"unsupported url|no suitable extractor|no video"),
]
_RULES = [(c, re.compile(p, re.I)) for c, p in _RULES]


def from_text(msg: str) -> str:
    # yt-dlp appends boilerplate that mentions cookies and logins to unrelated errors.
    msg = re.split(r"; please report this|Check if this post is accessible|Use --cookies", msg or "")[0]
    return next((c for c, p in _RULES if p.search(msg)), "provider_changed")


def describe(code: str) -> dict:
    title, hint = MESSAGES.get(code, MESSAGES["internal"])
    return {"code": code, "title": title, "hint": hint}
