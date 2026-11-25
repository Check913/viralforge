# ViralForge v2 — usine à Shorts « Éducation & Science » 100 % automatique

Bot autonome qui, **plusieurs fois par jour, 24/7** :

1. **scrape** la vidéo éducation & science **anglophone la PLUS POPULAIRE du moment**,
   toutes chaînes confondues — c'est la **VIDÉO** qui compte, pas la chaîne ;
   la recherche balaie tout YouTube (+ filet de recherche web) ;
2. télécharge la source, la **transcrit** (Whisper), détecte le **meilleur
   moment de 30–58 s** (LLM si clé API dispo, heuristique sinon) ;
3. génère un **commentaire raconté** (TTS neuronal), fond musical sombre
   intégré (royalty-free), **sous-titres karaoké** stylés ;
4. applique **toutes les modifications à la vidéo**, dont le **watermark du
   nom de TA chaîne** (découverte automatique via l'API YouTube) en haut à
   droite, sous l'UI Shorts, avec fondu d'entrée ;
5. publie sur YouTube **DIRECTEMENT PUBLIC à l'heure exacte** — aucune phase
   privée, aucune bascule — dans les créneaux les plus chauds de la heatmap
   (format 9:16, métadonnées US, catégorie Éducation, commentaire épinglé
   auto, sous-titres .srt uploadés), **uniquement si la sortie est US**
   (verrou geo fail-closed avant chaque upload) ;
6. **n'oublie jamais une vidéo utilisée** : mémoire permanente — une vidéo
   déjà utilisée n'est JAMAIS réutilisée.

Niche **verrouillée** : Éducation & Science (Education & Science),
sources 100 % EN, audience ciblée US. Rien d'autre n'est jamais scrapé.

---

## Architecture

| Module | Rôle |
|---|---|
| `bot.py` | Orchestrateur : `--auto` = scrape + pipeline complet (+ publication) |
| `vf_scrape.py` | Scraping « partout » multi-étages, scoring **popularité de la vidéo**, anti-réutilisation **permanente**, **détection stricte d'overlays** |
| `vf_download.py` | Téléchargement full source (best ≤1080p) via yt-dlp |
| `vf_transcribe.py` | Whisper (faster-whisper) sur audio 16 kHz, par chunks de 5 min |
| `vf_analyze.py` | Choix du moment viral (LLM auto / heuristique) |
| `vf_tts.py` | Voix narration (edge-tts, voix US crédible) |
| `vf_music.py` | Fond musical « Deep Storyteller » généré (aucune licence à gérer) |
| `vf_meta.py` | Titre/description/tags/commentaire (LLM auto / gabarits) |
| `vf_captions.py` | Sous-titres karaoké ASS (libass) |
| `vf_edit.py` | Rendu final ffmpeg : crop 9:16 + blur + mixage audio + **watermark** |
| `vf_brand.py` | Watermark PNG de la chaîne (police Montserrat incluse) |
| `vf_upload.py` | Publication API YouTube : upload **directement public**, vérif pays US, playlist, commentaire épinglé, sous-titres |
| `vf_schedule.py` | Scheduler « jamais rater une heure » + `--now` (test immédiat) + `--rescue` |
| `vf_config.py` | Config defaults + `viralforge.toml` + overrides env (zéro secret dans le repo) |

## Popularité de la VIDÉO, pas la chaîne

Le classement (`_score`) est **centré vidéo, agnostique de la chaîne** :

- **vues absolues dominent** (jusqu'à 50 pts : `50·log10(vues+1)/7`) ;
- momentum vues/jour (15), engagement likes/vues (15), fraîcheur (15) ;
- pertinence éducation & science (10), forme durée 2,5 min–30 min (10) ;
- propreté de la chaîne : simple **tie-break +3** ; chaînes « talking-head »
  (visage centré = incadrable en 9:16) : −25.

Aucune chaîne n'est privilégiée : la recherche tourne sur une banque de
requêtes tournante (rotation par jour) et une cascade d'élargissements
(fraîche banque large → vues assouplies → recency large → evergreen →
recherche web DuckDuckGo limitée à YouTube). Le bot **cherche partout**.

## Exigence « aucun logo, aucun sous-titre incrusté » (STRICTE, toute vidéo)

`check_burned_overlay` s'applique à **CHAQUE vidéo téléchargée, sans
aucune exception** (le contournement « chaîne de confiance » a été supprimé) :

- grille **3×3 sur toute l'image + bande basse pleine largeur** ;
- une tuile qui reste **pixel-statique** sur tous les échantillons tout en
  contenant des **bords type texte** = logo/watermark gravé ou sous-titres
  gravés → **rejet immédiat** de la source ;
- la source rejetée est **blacklistée pour toujours** et le candidat suivant
  du classement est essayé automatiquement — le bot n'abandonne jamais ;
- **rien ne doit prouver** la chaîne d'origine sur la vidéo finale.

## Anti-réutilisation PERMANENTE

`data/used_videos.json` : dès qu'une vidéo est choisie (ou rejetée pour
overlay), elle est enregistrée **pour toujours** (`history_forget_days = 0`).
Une vidéo déjà utilisée ne peut plus jamais être resélectionnée.

## Publication DIRECTEMENT PUBLIC à l'heure exacte

Un cycle = **une fenêtre** :

- **H-20 min** : le **scrape démarre tout de suite** (pas d'attente de l'heure
  de publication) : pré-génération complète (scrape → pipeline → watermark →
  package) → contrat `data/pending_publish.json` ;
- **H:00 pile** : preuve du pays de sortie (fail-closed) puis upload
  **DIRECTEMENT PUBLIC** — aucune phase privée, aucune bascule
  (`scheduling = "direct"`) ;
- vérification `privacyStatus == public`, fenêtre marquée servie ;
- **H+30** : cron de rattrapage si le run principal a échoué ;
- `python vf_schedule.py --now` : test manuel — produit et publie
  **immédiatement, directement public**.

Créneaux (heatmap audience YouTube 28 jours, GMT+0) : **00, 01, 02, 21, 22, 23
UTC** = soirée US 19h-22h ET + bloc 16h-18h ET. 6 publications/jour = plafond
du quota API YouTube par défaut.

### Verrou géo US (à tout prix)

Avant CHAQUE upload : `check_exit_country(force=True)` — si l'IP de sortie
n'est pas US, la publication est **refusée** (fail-closed). En CI
(`VF_GEO_CHECK=strict`) les runners GitHub sont hébergés aux USA ; en local,
un proxy US (`VF_UPLOAD_PROXY`) peut être branché.

### GitHub Actions (24/7 sans machine allumée)

`.github/workflows/viralforge.yml` : 3 couches de cron par fenêtre
(pregen H-20 / main H:00 / safety H+30), anti-doublon par état committé
(`data/` est commité à la fin de chaque run avec rebase+retries),
`workflow_dispatch` = publication immédiate **direct public** (`--now`).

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
- `used_videos.json` — mémoire anti-réutilisation **permanente** des sources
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
l'usage rationnel de ta juridiction et assume la responsabilité de tes
publications. Utilise-le sur tes propres chaînes et avec les autorisations
nécessaires.
