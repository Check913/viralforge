# ViralForge v2 — usine à Shorts « True Crime » 100 % automatique

Bot autonome qui, **plusieurs fois par jour, 24/7** :

1. **scrape** LA meilleure vidéo true-crime **anglophone** du moment (chaînes
   propres SANS logo incrusté ni sous-titres gravés) ;
2. télécharge la source, la **transcrit** (Whisper), détecte le **meilleur
   moment de 30–58 s** (LLM si clé API dispo, heuristique sinon) ;
3. génère un **commentaire raconté** (TTS neuronal), fond musical sombre
   intégré (royalty-free), **sous-titres karaoké** stylés ;
4. incruste le **watermark de TA chaîne** (découverte automatique via l'API
   YouTube) en haut à droite, sous l'UI Shorts, avec fondu d'entrée ;
5. publie sur YouTube **à l'heure exacte** dans les créneaux les plus chauds
   de ta heatmap d'audience (format 9:16, métadonnées US, catégorie
   Entertainment, commentaire épinglé auto, sous-titres .srt uploadés) ;
6. **n'oublie jamais une fenêtre** : pré-génération H-20, upload privé H-2,
   bascule public pile à H:00, watchdog de rattrapage toutes les 15 min.

Niche **verrouillée** : Faits Divers & Histoires Sordides (true crime),
sources 100 % EN, audience ciblée US. Rien d'autre n'est jamais scrapé.

---

## Architecture

| Module | Rôle |
|---|---|
| `bot.py` | Orchestrateur : `--auto` = scrape + pipeline complet (+ publication) |
| `vf_scrape.py` | Scraping multi-étages de la niche, scoring, anti-doublons, **filte chaînes à logo/sous-titres incrustés** |
| `vf_download.py` | Téléchargement full source (best ≤1080p) via yt-dlp |
| `vf_transcribe.py` | Whisper (faster-whisper) sur audio 16 kHz, par chunks de 5 min |
| `vf_analyze.py` | Choix du moment viral (LLM auto / heuristique) |
| `vf_tts.py` | Voix narration (edge-tts, voix US sombre) |
| `vf_music.py` | Fond musical « Deep Storyteller » généré (aucune licence à gérer) |
| `vf_meta.py` | Titre/description/tags/commentaire (LLM auto / gabarits) |
| `vf_captions.py` | Sous-titres karaoké ASS (libass) |
| `vf_edit.py` | Rendu final ffmpeg : crop 9:16 + blur + mixage audio + **watermark** |
| `vf_brand.py` | Watermark PNG de la chaîne (police Montserrat incluse) |
| `vf_upload.py` | Publication API YouTube : upload résiliable, vérif pays US, playlist, commentaire épinglé, sous-titres, flip public |
| `vf_schedule.py` | Scheduler « jamais rater une heure » + `--rescue` watchdog |
| `vf_config.py` | Config defaults + `viralforge.toml` + overrides env (zéro secret dans le repo) |

## Exigence « sources propres » (pas de logo ni sous-titres incrustés)

Pour pouvoir recadrer/recycler la source sans bruit visuel parasite, le scraper
applique **deux barrières** :

1. **Chaînes de confiance pré-validées** (priorité absolue au scoring) :
   Dr Insanity, Rotten Mango, MrBallen, Scary Interesting, Explore With Us,
   JCS - Criminal Psychology, Disturban, FactFaction, Truly Criminal.
   Les chaînes « talking-head » centrées visage (Bailey Sarian, Kendall Rae,
   Annie Elise…) sont **écartées** du picking.
2. **Détection pixel d'overlays incrustés** (`check_burned_overlay`) sur la
   vidéo téléchargée : coins hauts (logo chaîne), bande basse (sous-titres
   gravés), coin bas-droit (watermark). Si détection → la source est
   **blacklistée** (45 jours) et le candidat suivant du classement est essayé
   automatiquement — le bot n'abandonne jamais.

Les requêtes de recherche sont filtrées (`intro/outro/reaction/podcast/…`)
et le scoring privilégie : vues élevées, fraîcheur ≤ 30 jours, durée 2,5 min–2 h,
titre/documentaire narré — puis les chaînes trusted.

## Publication à l'heure exacte (modèle prouvé AutoPipe)

Un cycle = **une fenêtre** :

- **H-20 min** : pré-génération complète (scrape → pipeline → watermark → package)
  → contrat `data/pending_publish.json` ;
- **H-2 min** : preuve du pays de sortie (fail-closed), upload **privé** ;
- **H:00 pile** : bascule **public** (mode `flip`), vérification, fenêtre marquée servie ;
- le contrat périmé avec vidéo privée est **secouru** (flip forcé) par le
  watchdog ou le run suivant — une vidéo n'est jamais perdue en privé ;
- fenêtres rattrapables jusqu'à H+75 min au-delà → skip et passage à la suivante.

Créneaux (heatmap audience YouTube 28 jours, GMT+0) : **00, 01, 02, 21, 22, 23 UTC**
= soirée US 19h-22h ET + bloc 16h-18h ET. 6 publications/jour = plafond du
quota API YouTube par défaut.

### GitHub Actions (24/7 sans machine allumée)

`.github/workflows/viralforge.yml` : 3 couches de cron par fenêtre
(pregen H-20 / main H:00 / safety H+10), anti-doublon par état committé
(`data/` est commité à la fin de chaque run avec rebase+retries),
déclenchement manuel possible (`at_hour` optionnel).

`.github/workflows/watchdog.yml` : toutes les 15 min, `vf_schedule.py --rescue`
ne fait QU'UNE chose : basculer en public une vidéo privée dont la fenêtre est
passée (job mort après l'upload). Aucune course avec les jobs de fenêtre.

Secrets à créer (repo → Settings → Secrets and variables → Actions) :

```
gh secret set CLIENT_SECRET_JSON < client_secret.json
gh secret set YOUTUBE_TOKEN_JSON < token.json
```

(`token.json` = OAuth refresh token de TA chaîne — réutilise celui d'AutoPipe.)

### En local (Windows)

```
run.bat              -> AUTO : scrape + pipeline + publication immédiate
run.bat test         -> AUTO sans publication (package seul)
run.bat daemon       -> 24/7 local : sert toutes les fenêtres, ne rate rien
run.bat window       -> un cycle de fenêtre maintenant
run.bat rescue       -> watchdog local : flip des contrats privés périmés
run.bat <url-youtube>-> pipeline manuel sur une URL précise
```

## Configuration

Tout est dans `viralforge.toml` (commenté). Les valeurs par défaut du code
suffisent. Overrides utiles en CI : `VF_UPLOAD_PROXY` (proxy US),
`VF_GEO_CHECK=strict`, `VF_POST_HOURS=0,1,2,21,22,23`,
`VF_CLIENT_SECRETS` / `VF_TOKEN_FILE` (chemins).

Aucun secret n'est versionné : `client_secret.json` / `token.json` sont
détectés automatiquement (install AutoPipe locale, racine du repo, ou chemins
de config) ; les clés LLM restent dans l'environnement
(`GEMINI_API_KEY` / `OPENAI_API_KEY`).

## Fichiers d'état (`data/`, commités par le CI)

- `schedule_state.json` — compteur du jour + fenêtres servies (anti-doublon)
- `pending_publish.json` — contrat de la fenêtre en cours (vidéo + metadata)
- `last_publish.json` — dernière publication réussie
- `used_videos.json` — mémoire anti-doublons des sources (45 jours)
- `scrape_report.json` — détail du dernier scraping (top candidats + scores)
- `channel_identity.json` — identité de chaîne résolue (watermark + signatures)
- `last_production.json` — descriptif de la dernière vidéo produite

## Dépendances

Voir `requirements.txt` : yt-dlp, faster-whisper, edge-tts, numpy, Pillow,
requests, google-api-python-client (+ tomli). ffmpeg doit être installé
(sur le runner GitHub : `ffmpeg fontconfig fonts-liberation` — déjà dans le
workflow ; en local : ffmpeg dans le PATH).

## Avertissement

Ce projet réutilise des extraits d'œuvres tierces avec crédit de la source en
description. L'usage du contenu d'autrui reste soumis au droit d'auteur et aux
règles YouTube : vérifie les claim/Content ID, reste dans les limites de
l'usage rationnel de ton juridiction et assume la responsabilité de tes
publications. Utilise-le sur tes propres chaînes et avec les autorisations
nécessaires.
