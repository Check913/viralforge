"""ViralForge v2 - configuration loader (viralforge.toml + env overrides).

The committed viralforge.toml contains NO secrets: YouTube OAuth files are
pointed to by path (local machine) or injected as CI secrets. API keys stay
in environment variables (GEMINI_API_KEY / OPENAI_API_KEY).
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

DEFAULTS = {
    "niche": {
        # THE ONE niche this bot serves. Nothing else is ever scraped.
        "name": "Faits Divers & Histoires Sordides (True Crime)",
        "language": "en",                      # English-only sources
        "region": "US",                        # US audience
        "queries": [
            "true crime documentary full",
            "unsolved mystery case documentary",
            "cold case solved documentary",
            "real crime story full documentary",
            "murder mystery documentary",
            "true crime recap case",
            "disturbing true crime case",
            "true crime storytelling",
            "crime scene investigation documentary",
            "true scary story real crime",
            "missing person case documentary",
            "kidnapping case documentary true story",
            "true crime case breakdown",
            "infamous killers documentary",
            "true crime evidence timeline",
            "dark documentary true crime",
            "full true crime documentary 2026",
            "most viewed true crime documentary",
            "shocking true crime case full documentary",
            "police interrogation documentary full",
        ],
        "extra_tags": [
            "true crime", "true crime shorts", "crime story", "unsolved mystery",
            "cold case", "true crime documentary", "real crime", "murder mystery",
            "true story", "crime recap", "true crime community", "dark documentary",
            "scary true story", "detective case", "true crime 2026",
        ],
    },
    "scrape": {
        "max_candidates": 64,          # flat-search candidates considered
        "enrich_top": 18,              # full metadata probes (paced)
        "recency_days": 30,            # stage-1 freshness window
        "min_duration": 150,           # seconds (source must hold a 30-58s gem)
        "max_duration": 7200,
        "min_views": 20000,            # relaxed stage by stage if needed
        "pacing_seconds": 0.6,         # anti-ban pacing between probes
        "overlay_check": True,         # STRICT on EVERY video: reject any
                                       # downloaded source with burned logos /
                                       # burned-in subtitles (no trusted bypass,
                                       # nothing may reveal the source channel)
        "history_file": "data/used_videos.json",
        "history_forget_days": 0,      # 0 = NEVER forget: a used video is
                                       # banned forever
        "report_file": "data/scrape_report.json",
    },
    "brand": {
        "enabled": True,
        "channel_name": "",            # empty = auto-discover via YouTube API
        "position": "top-right",       # top-right = clear of Shorts UI + captions
        "margin_x": 36,
        "margin_y": 286,               # below the Shorts top UI overlay (~234px)
        "font_size_ratio": 0.028,      # x video height -> 54px @ 1080x1920
        "opacity": 0.78,               # transparent but clearly visible
        "accent_color": "#E4003A",     # crime-red accent bar
        "text_style": "upper",         # UPPERCASE wordmark
        "outline_px": 3,
        "shadow": True,
        "fade_in": 0.8,                # seconds
        "tagline": "",                 # optional suffix, e.g. " | TRUE CRIME"
    },
    "publish": {
        "enabled": True,
        "privacy": "public",           # direct public when not scheduling
        "force_public": True,          # never private unless scheduled window
        "category_id": "24",           # 24 Entertainment (crime storytelling)
        "metadata_language": "en-US",  # US localization (a tout prix)
        "made_for_kids": False,
        "client_secrets": "",          # empty = auto-detect (AutoPipe install)
        "token_file": "",              # empty = auto-detect (AutoPipe install)
        "playlist_title": "",
        "auto_comment": True,
        "comment_template": "",        # empty = built-in true-crime template
        "daily_limit": 6,
        "scheduling": "direct",        # direct = upload PUBLIC at the exact
                                       # hour: no private phase, no flip
                                       # ("directement a tout prix");
                                       # flip | publish_at remain available
        "credit_source": True,         # credit the source video in description
    },
    "schedule": {
        # Heures de publication (UTC) issues de la heatmap audience YouTube
        # ("Quand vos spectateurs sont-ils sur YouTube ?", GMT+0000, 28 jours,
        # 2026-11-18) : deux blocs chauds [00h-02h] = soiree US 19h-22h ET
        # et [21h-23h] = 16h-18h ET ; secondaire 15h-19h.
        "post_hours_utc": [0, 1, 2, 21, 22, 23],
        "pregen_minutes": 20,          # pre-generation starts H-20
        "publish_lead_s": 120,         # wake up 2 min before the target
        "window_horizon_minutes": 75,  # catch-up window limit (ponctualite)
        "state_file": "data/schedule_state.json",
        "pending_file": "data/pending_publish.json",
        "last_publish_file": "data/last_publish.json",
    },
    "network": {
        "geo_check": "strict",         # strict: refuse to publish outside the
                                       # US (US localization at all costs)
        "geo_check_url": "http://ip-api.com/json/?fields=status,message,country,countryCode,query,proxy,hosting,isp",
        "geo_check_ttl_min": 30,
        "geo_expected_country": "US",
        "upload_proxy": "",            # US HTTP proxy for ALL publishing traffic
        "proxy_mode": "direct",        # direct | fix | keep
    },
    "pipeline": {
        # --auto defaults handed to the render pipeline
        "voice": "en-US-AndrewMultilingualNeural",
        "rate": "-4%",
        "pitch": "-6Hz",               # darker = true-crime storyteller
        "music": "built",
        "layout": "blur",
        "model": "small",
        "min_sec": 30.0,
        "max_sec": 58.0,
        "font_size": 58,
        "marginv": 340,
        "highlight": "alternate",
        "t0": 0.6,
        "fps": 30,
        "music_volume": 0.16,
        "original_volume": 0.10,
    },
    "paths": {
        "output_root": "output",
        "data_dir": "data",
        "fonts_dir": "fonts",
    },
}

# Known local install of AutoPipe (holds a working OAuth token + client secret)
_AUTOPIPE_DIRS = [
    Path(r"C:\Users\check\OneDrive\Documents\AutoPipe quiz"),
    Path(r"C:\Users\check\OneDrive\Documents\AutoPipe  amazing deo"),
]


def _deep_merge(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(root=None):
    """Defaults <- viralforge.toml (if present) <- env tweaks. Never raises."""
    cfg = _deep_merge(DEFAULTS, {})
    root = Path(root) if root else ROOT
    toml_path = root / "viralforge.toml"
    if toml_path.exists():
        try:
            try:
                import tomllib as _toml  # Python 3.11+
            except ImportError:
                import tomli as _toml
            with open(toml_path, "rb") as fh:
                data = _toml.load(fh)
            cfg = _deep_merge(cfg, data)
        except Exception as exc:  # noqa: BLE001
            print("[config] viralforge.toml illisible (%s) -> defaults" % exc)
    # Env overrides (CI-friendly, zero secrets on disk in the repo)
    if os.environ.get("VF_UPLOAD_PROXY"):
        cfg["network"]["upload_proxy"] = os.environ["VF_UPLOAD_PROXY"]
    if os.environ.get("VF_GEO_CHECK"):
        cfg["network"]["geo_check"] = os.environ["VF_GEO_CHECK"]
    if os.environ.get("VF_TOKEN_FILE"):
        cfg["publish"]["token_file"] = os.environ["VF_TOKEN_FILE"]
    if os.environ.get("VF_CLIENT_SECRETS"):
        cfg["publish"]["client_secrets"] = os.environ["VF_CLIENT_SECRETS"]
    if os.environ.get("VF_POST_HOURS"):
        try:
            cfg["schedule"]["post_hours_utc"] = [
                int(h) for h in os.environ["VF_POST_HOURS"].split(",")]
        except ValueError:
            pass
    return cfg


def resolve_credentials(cfg, root=None):
    """Locate client_secret.json + token.json (local install or env)."""
    root = Path(root) if root else ROOT
    cs = cfg["publish"].get("client_secrets") or ""
    tk = cfg["publish"].get("token_file") or ""
    cs_p = Path(cs) if cs else None
    tk_p = Path(tk) if tk else None
    if not (cs_p and cs_p.exists() and tk_p and tk_p.exists()):
        for d in _AUTOPIPE_DIRS:
            c = d / "client_secret.json"
            t = d / "token.json"
            if c.exists() and t.exists():
                cs_p, tk_p = c, t
                break
    # CI layout: credentials dropped in the repo root by the workflow
    if not (cs_p and cs_p.exists() and tk_p and tk_p.exists()):
        c = root / "client_secret.json"
        t = root / "token.json"
        if c.exists() and t.exists():
            cs_p, tk_p = c, t
    return cs_p, tk_p
