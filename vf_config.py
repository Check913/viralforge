"""ViralForge v2 - configuration loader (viralforge.toml + env overrides).

The committed viralforge.toml contains NO secrets: YouTube OAuth files are
pointed to by path (local machine) or injected as CI secrets. API keys stay
in environment variables or in a git-ignored gemini_key.txt (file wins over
a stale env key). A local open-source model (Ollama) is the last fallback.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

DEFAULTS = {
    "niche": {
        # THE ONE niche this bot serves. Nothing else is ever scraped.
        "name": "Education & Science 🧪🧠 (Mind-Blowing Facts)",
        # NICHE LOCK: true par defaut - SEULE cette niche est jamais scrapee,
        # filtre mot-cle strict au niveau du TITRE, aucun bypass par chaine
        # (directive utilisateur : une seule niche, a tout prix).
        "language": "en",                      # English-only sources
        "region": "US",                        # US audience
        "queries": [
            "science documentary full",
            "space documentary full",
            "educational documentary full",
            "how the universe works documentary",
            "mind blowing science facts",
            "physics explained documentary",
            "human body documentary full",
            "deep sea documentary full",
            "ancient civilizations documentary",
            "chemistry explained documentary",
            "astronomy documentary full",
            "biology documentary full",
            "psychology explained documentary",
            "engineering explained documentary",
            "nature documentary full",
            "history explained documentary",
            "geography documentary full",
            "brain science documentary",
            "technology explained documentary",
            "best science documentary 2026",
        ],
        "extra_tags": [
            "education", "science", "science shorts", "educational", "did you know",
            "science facts", "space documentary", "physics", "biology", "astronomy",
            "learn something new", "science documentary", "mind blowing facts",
            "stem education", "science explained", "education 2026",
        ],
    },
    "scrape": {
        "max_candidates": 64,          # flat-search candidates considered
        "enrich_top": 18,              # full metadata probes (paced)
        "recency_days": 30,            # stage-1 freshness window
        "min_duration": 150,           # seconds (source must hold a 30-58s gem)
        # 1800 s = 30 min max : transcription + pipeline d'une source tiennent
        # largement dans la fenetre CI d'une fenetre horaire (les sources de
        # 2 h faisaient exploser les runs precedents).
        "max_duration": 1800,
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
        "accent_color": "#00A8E8",     # science-blue accent bar
        "text_style": "upper",         # UPPERCASE wordmark
        "outline_px": 3,
        "shadow": True,
        "fade_in": 0.8,                # seconds
        "tagline": "",                 # optional suffix, e.g. " | SCIENCE"
    },
    "publish": {
        "enabled": True,
        "privacy": "public",           # direct public when not scheduling
        "force_public": True,          # never private unless scheduled window
        "category_id": "24",           # 24 = Entertainment (movie-scene Shorts:
                                       # Education mislabels film content and
                                       # suppresses the movie/entertainment
                                       # audience surface)
        "metadata_language": "en-US",  # US localization (a tout prix)
        "made_for_kids": False,
        "client_secrets": "",          # empty = auto-detect (AutoPipe install)
        "token_file": "",              # empty = auto-detect (AutoPipe install)
        "playlist_title": "",
        "auto_comment": True,
        "comment_template": "",        # empty = built-in education & science template
        "daily_limit": 24,             # garde-fou anti-runaway (24 fenetres) ;
                                       # le VRAI plafond = quota API (ledger)
        # Rotation de quota multi-projets : chaque projet Google Cloud porte
        # son propre budget YouTube Data API (~10 000 unites/jour, ~2 200
        # unites par publication -> ~4 publications/jour/projet). Le ledger
        # data/quota_state.json, commite par le workflow, partage l'etat.
        "quota_budget": 10000,
        "quota_ledger_file": "data/quota_state.json",
        "spread_when_limited": True,   # capacite < 24/j -> espacer les
                                       # publications sur toute la journee
        "scheduling": "direct",        # direct = upload PUBLIC at the exact
                                       # hour: no private phase, no flip
                                       # ("directement a tout prix");
                                       # flip | publish_at remain available
        "credit_source": True,         # credit the source video in description
    },
    "schedule": {
        # Publication TOUTES LES HEURES (24 fenetres/jour) - demande
        # explicite : "realement chaque heure". Le rythme reel suit le quota
        # API disponible (ledger multi-projets) : spread_when_limited espace
        # les publications tant qu'il manque des projets, et toutes les
        # fenetres servent des que le quota suit.
        "post_hours_utc": list(range(24)),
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
        "pitch": "-2Hz",               # slightly deep = credible science narrator
        # TRENDING by default: every production gets a real, popular
        # background song (see [music]); built-in synth stays the fallback.
        "music": "trending",
        "layout": "blur",
        "model": "small",
        "min_sec": 30.0,
        "max_sec": 58.0,
        "font_size": 58,
        "marginv": 340,
        "highlight": "alternate",
        # v3 SYNC: t0 is now the shared offset of the voice (adelay) AND of the
        # caption words (both come from the measured, trimmed TTS timing) -
        # sync is exact by construction, and the closed-loop QA (vf_sync)
        # fails the run if the caption ever drifts from the real sound.
        "t0": 0.25,
        "sync_lead_keep": 0.12,        # breathing margin kept before word 1
        "sync_tolerance": 0.35,        # caption/onset tolerance for the QA
        "end_pad": 0.5,                # tail after the last word (loop-friendly)
        # HOOK CARD: on-screen text in the first ~2 s (strongest Shorts topic
        # signal + retention hook). Drawn from the VO script itself.
        "hook_enabled": True,
        "hook_until": 2.2,
        "hook_fontsize": 64,
        "hook_marginv": 880,
        "hook_max_chars": 56,
        "fps": 30,
        # music louder than the old 0.16: the popular background song must be
        # clearly FELT to captivate - the sidechain duck still keeps the voice
        # the loudest element at all times (vf_edit).
        "music_volume": 0.20,
        "original_volume": 0.0,
    },
    "music": {
        # TRENDING BACKGROUND SONGS (user directive): every production gets a
        # real popular track actually used across YouTube videos. Sources:
        # ncs.io ranked popularity (Spotify plays + NCS downloads) -> NCS
        # YouTube channel view ranking (yt-dlp fallback). The narration voice
        # ALWAYS stays the loudest element (renderer sidechain ducking).
        "max_tracks": 40,            # manifest size (popularity-ranked)
        "manifest_max_age_days": 14, # rebuild cadence (CI commits it back)
        "rotate_days": 7,            # v5: pool of ~40 tracks; 21d exhausted the
                                     # pool (music_manifest) -> builtin synth
                                     # fallback made every Short sound alike.
                                     # 7d reuses a track only after 6 others.
        "prefer_instrumental": True, # no vocal competition under the VO
        "min_track_seconds": 65,     # must cover a full 58 s Short
        "max_track_seconds": 420,
        "start_mode": "auto",       # auto = measured music onset | random | start
        "fade_in_s": 1.0,
        "fade_out_s": 2.0,
        "credit": True,              # attribution line in the description
        "request_pacing_s": 0.45,    # anti-ban pacing for ncs.io requests
        "yt_source_channels": ["https://www.youtube.com/@NoCopyrightSounds/videos"],
    },
    "edit": {
        # RETENTION EFFECTS applied to EVERY video (2026 Shorts research):
        # slow punch-in zoom (a visual change on every frame), color pop
        # (saturation/contrast lift so the frame reads in the feed) and a
        # soft vignette (eye locked center-screen). Applied BEFORE captions
        # so text stays crisp. Tunable/disable-able here - never silently.
        "zoom": True,
        "zoom_max": 1.08,          # punch-in factor reached at the last frame
        "saturation": 1.16,
        "contrast": 1.05,
        "vignette": True,
    },
    "thumbnail": {
        "enabled": True,               # auto thumbnail (best frame + hook)
    },
    "llm": {
        # Providers for moment analysis + packaging, in order:
        # Gemini (key) -> OpenAI (key) -> LOCAL open-source model (Ollama).
        # A provider that dies (invalid key / quota exhausted) is skipped for
        # the rest of the run; the next one takes over automatically.
        "local_enabled": True,
        "local_base_url": "http://127.0.0.1:11434",   # Ollama default
        "local_model": "gemma3:4b",   # open weights, multimodal, runs on CPU
        "local_timeout_s": 300,
        "local_keep_alive": "30m",    # keep the model warm between calls
        "local_num_predict": 900,     # cap thinking-models that never stop
    },
    "movies": {
        # MOVIE NICHE (user pivot): striking-scene edits of trending US movies.
        # movie_mode itself lives in [niche]; everything engine-side is here.
        "per_run": 3,               # trending-movie batch size per discovery
        "window_len": 45.0,         # scene window seconds (Short length)
        "cut_points": 3,            # v5: 3 beat-locked zoom-punches per Short
                                     # (visual change every ~10s + hook = the
                                     # 2026 retention contract; research:
                                     # visual variation every 3-5s minimum)
        "llm_arbiter": True,        # LLM picks THE striking scene among finalists
        "music_volume": 0.11,       # ducked music bed (movie audio is the star)
        "layout": "crop",           # full-bleed 9:16 (movie-edit aesthetic)
        "min_source_duration": 90.0,
        "max_source_duration": 1200.0,
        "probe_max": 10,            # paced full-metadata probes per discovery
        "max_source_decode_s": 1500.0,  # scene-scan decode cap
        "scan_step_s": 4.0,         # window scan step
        # v5.1 QUALITE IMAGE + RECENCE (retours utilisateur) : plancher de
        # resolution des sources (rejet si la sonde connait une hauteur
        # video < plancher ; hauteur inconnue = passee) et annee minimale
        # des films montes (0 = pas de plancher) + bonus fraicheur.
        "min_source_height": 720,
        "min_year": 2015,
        # v6 BUZZ US : ce dont le public parle/se dispute (Reddit OAuth ->
        # PullPush -> commentaires YouTube) pese dans la decouverte ET dans
        # le choix de la scene (repliques ancrees + zone du film).
        "reddit_buzz": True,
        # v7 OMNI ('scrape tout') : couche d'acquisition universelle
        # (Wikiquote -> repliques canoniques, Wikipedia -> Reception/
        # Controversy, RT/Metacritic -> verdict presse, JustWatch -> dispo
        # legale US, archive.org -> footage domaine public). Enrichit chaque
        # film ET elargit la decouverte hors charts.
        "omni_enrich": True,
        "omni_discovery": True,
        "omni_discovery_max": 40,   # nouveaux candidats hors charts max
        # v5 REAL-FOOTAGE GATE (vf_footage): thresholds for the slideshow
        # detector. Fixtures (static slideshow / Ken-Burns slop / testsrc2)
        # land far from these boundaries; re-tune only with measured data.
        "footage_check": True,
        "footage_gap_short": 0.35,
        "footage_gap_long": 2.5,
        "footage_pairs": 16,
        "footage_pairs_long": 10,
        "footage_static_thr": 0.8,
        "footage_alive_thr": 2.6,
        "footage_cut_thr": 12.0,
        "footage_max_static_ratio": 0.72,
        "footage_min_alive_ratio": 0.15,
        "footage_min_mean_motion": 0.9,
        "footage_cut_suspect_motion": 2.2,
        "footage_min_cut_spike_ratio": 0.03,
        "montage": True,            # v5: multi-shot montage arc (hook shot ->
                                     # build -> peak -> outro). The pro engine
                                     # existed but was OFF, so every Short was
                                     # ONE static 45s take - flat retention.
        "card_seconds": 3.0,        # outro title card length
        # REAL-FRAME OUTRO: stills of the KEPT scene cross-fade onto the
        # movie title card (0 stills = disabled).
        "outro_stills": 3,
        "outro_still_seconds": 1.2,  # each still on screen before its x-fade
        "outro_xfade": 0.6,          # cross-fade duration between stills/card
        "grade_saturation": 1.15,   # cinematic grade on every shot
        "grade_contrast": 1.06,
        # reference h1k5iG9UIHc signature: the climax collapses to near-B&W
        # (measured saturation 0.133 -> 0.017) - PEAK shots get this grade
        "peak_saturation": 0.18,
        # slow-mo retiming: "off" = setpts+fps dup/drop (CI-proven, zero
        # timeout risk) | "blend" | "mci" (minterpolate - single-threaded,
        # can take minutes per shot on 4K: opt-in only, auto-fallback to off
        # on per-part failure)
        "slowmo_mode": "off",
        # PRO DIALOGUE SUBTITLES on the montage extract (2026-12 research):
        # word-synced bold uppercase captions burned on feature/hook/peak
        # shots; outro flash-cuts stay caption-free (too fast to read).
        "dialogue_subs": True,
        "dialogue_fontsize": 74,
        # FULL-MOVIE SOURCE mode: discovery targets actual full-film uploads
        # ("... full movie") and the engine reads the WHOLE runtime, never
        # a fan-made clip. height=2160 = 4K (voir v6 ci-dessous).
        "full_movie_source": True,
        "full_min_duration": 2400.0,   # 40 min listed duration = a real film
        "full_max_duration": 14400.0,  # 4 h hard cap
        # v6 : 2160 = 4K. Le Short etant un recadrage 9:16 (~56 % de la
        # largeur), un 1080p ne laisse que 607px utiles ; un 2160p en laisse
        # 1215. L'echelle de formats (vf_download._fmt) plafonne la taille du
        # fichier et retombe sur 1440/1080 si le 4K est trop gros.
        "height": 2160,
        "scene_transcribe_margin": 45.0,  # ASR pad around each scan span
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
    if os.environ.get("VF_LOCAL_LLM_URL"):
        cfg["llm"]["local_base_url"] = os.environ["VF_LOCAL_LLM_URL"]
    if os.environ.get("VF_LOCAL_LLM_MODEL"):
        cfg["llm"]["local_model"] = os.environ["VF_LOCAL_LLM_MODEL"]
    if os.environ.get("VF_LOCAL_LLM_DISABLE"):
        cfg["llm"]["local_enabled"] = False
    if os.environ.get("VF_LOCAL_LLM_TIMEOUT_S"):
        try:
            cfg["llm"]["local_timeout_s"] = int(os.environ["VF_LOCAL_LLM_TIMEOUT_S"])
        except ValueError:
            pass
    if os.environ.get("VF_LOCAL_LLM_NUM_PREDICT"):
        try:
            cfg["llm"]["local_num_predict"] = int(os.environ["VF_LOCAL_LLM_NUM_PREDICT"])
        except ValueError:
            pass
    return cfg


def iter_credential_sets(cfg=None, root=None):
    """Tous les jeux de credentials OAuth utilisables, ordre de rotation.

    Chaque entree = un projet Google Cloud INDEPENDANT = son propre quota
    quotidien YouTube Data API (~10 000 unites). Le scheduler horaire tourne
    sur ces projets via le ledger partage (data/quota_state.json) :
      - creds/N/client_secret.json + creds/N/token.json (slots CI 1..8,
        restores depuis GOOGLE_CLIENT_SECRET_JSON_N / GOOGLE_TOKEN_JSON_N) ;
      - publish.client_secrets/token_file (config explicite ou VF_* env) ;
      - installs locales AutoPipe (machine locale, projet unique) ;
      - client_secret.json + token.json a la racine (layout CI historique).
    Dedup par chemin resolu ; un jeu n'est valide qu'avec LES DEUX fichiers.
    """
    cfg = cfg if cfg is not None else load_config()
    root = Path(root) if root else ROOT
    out, seen = [], set()

    def _add(label, c, t):
        try:
            key = (str(c.resolve()), str(t.resolve()))
        except OSError:
            key = (str(c), str(t))
        if key in seen:
            return
        seen.add(key)
        out.append({"label": label, "client_secrets": c, "token": t})

    pub = cfg.get("publish") or {}
    cs = pub.get("client_secrets") or ""
    tk = pub.get("token_file") or ""
    if cs and tk:
        c, t = Path(cs), Path(tk)
        if c.exists() and t.exists():
            _add("P-env", c, t)
    for i in range(1, 9):
        c = root / "creds" / str(i) / "client_secret.json"
        t = root / "creds" / str(i) / "token.json"
        if c.exists() and t.exists():
            _add("P%d" % i, c, t)
    for d in _AUTOPIPE_DIRS:
        c, t = d / "client_secret.json", d / "token.json"
        if c.exists() and t.exists():
            _add("P-local", c, t)
    c, t = root / "client_secret.json", root / "token.json"
    if c.exists() and t.exists():
        _add("P-root", c, t)
    return out


def resolve_credentials(cfg, root=None):
    """Locate client_secret.json + token.json (first usable credential set)."""
    root = Path(root) if root else ROOT
    sets = iter_credential_sets(cfg, root)
    if sets:
        return sets[0]["client_secrets"], sets[0]["token"]
    cs = cfg["publish"].get("client_secrets") or ""
    tk = cfg["publish"].get("token_file") or ""
    return (Path(cs) if cs else None), (Path(tk) if tk else None)
