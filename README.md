# ViralForge v3 — usine à Shorts « Éducation & Science » 100 % automatique

**v3 = synchro voix/sous-titres PARFAITE, garantie par construction** : les
sous-titres karaoké sont construits à partir des timings par mot de la voix
réellement générée (edge-tts WordBoundary), jamais du transcript de la source.
Chaque production passe une **QA de synchro en boucle fermée** (ré-détection des
attaques de parole sur la voix finale) : couverture < 85 % ou dérive > 0.35 s
= run échoué (fallback : alignement forcé Whisper sur l'audio réel). Le rapport
est conservé dans `data/last_production.json` → `sync_report`.

Preuve sur production réelle (test v3, source Kurzgesagt 11 min) :
`43 mots, coverage=100%, max_dev=0.000s, pass=true`.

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

## v5 — la niche FILMS devient propre (post-mortem des 5 publications ratées)

Le pivot films (v4) a produit 5 Shorts à 0–107 vues. Cause racine prouvée
(`data/last_production.json`) : des faux « full movie » générés par IA
(`Narrative Motion Studio`) et des films NON SORTIS (Toy Story 5, Spider-Man:
Brand New Day) — les seules sources disponibles. v5 ferme chaque trou :

| Garantie | Ce que ça change |
|---|---|
| **Gate « vraie footage »** (`vf_footage.py`, fail-closed) | Paires d'images espacées 0,35 s / 2,5 s analysées avant TOUTE dépense (ASR, rendu) : slideshow statique et zoom Ken-Burns = REJET, vraie vidéo = OK. Réglable dans `[movies] footage_*` (`footage_check = false` pour désactiver). |
| **Gate « film sorti »** (`vf_movies._is_released`) | Un film n'est éditable que si le public US peut le REGARDER : date de sortie passée, ou année passée, ou (année courante) présence BoxOfficeMojo / TMDB now_playing. La gate s'applique AUSSI au cache de tendances (10 h). |
| **Anti-confusion de titres** (`_same_movie`, Jaccard ≥ 0.6) | « Moonwalker » et « Michael Jackson - Moonwalker » ne sont plus deux entrées du classement (bug des 5 vidéos identiques en ~34 h). |
| **Cooldown par film** (~20 h, `data/movie_runs.json`) | `record_movie_run()` est appelé après chaque rendu réussi : `next_batch` saute le film fraîchement monté ; en cas d'épuisement, on retombe sur les films les MOINS récents. |
| **Vélocité des trailers** | 1 sonde yt-dlp (métadonnées, sans téléchargement) sur « {titre} official trailer » pour le top du classement : bonus vues/jour plafonné à 40 pts. `VF_TRAILER_VELOCITY=0` désactive, `VF_VELOCITY_TOP` (défaut 12) borne le nombre de sondes. |
| **Échelle de sources** | Film complet d'abord ; si AUCUN upload complet valide n'existe, **replie automatique sur les clips officiels** (Movieclips, studios) au lieu d'un run mort. |
| **Filtres anti-IA-slop** (`vf_scrape.py`) | `narrative motion`, « AI film/generated », « concept trailer », « fan film », `midjourney`, `sora` = rejet au titre. « A.I. Rising » (vrai film) passe. |
| **Montage pro activé** | `montage = true` + `cut_points = 3` zoom-punches calés sur le beat + dialogue subs : l'arc hook→build→peak→outro existait mais était désactivé (chaque Short = un plan unique de 45 s). |
| **Musique** | `rotate_days = 21 → 7` : la fenêtre 21 jours épuisait le pool (~40 titres) → tout finissait sur le synthé intégré. |
| **Catégorie** | `category_id = 27 (Education) → 24 (Entertainment)` : un Short film étiqueté Éducation n'atteint jamais l'audience films. |
| **Packaging v5** (`vf_meta.py`) | 6 formats de titres en rotation déterministe (CRC32 par film+jour), CTA polarisés en pool, hook ≤ 42 chars, contrat OPEN LOOP (le titre promet, la scène paie à la fin). |

Setup v5 : `gh secret set TMDB_API_KEY < clé` (gratuite sur themoviedb.org) —
injectée dans le step « Produire et publier ». Tests hors-ligne :
`python -m unittest tests.test_v5 -v`.

---

## Architecture

| Module | Rôle |
|---|---|
| `bot.py` | Orchestrateur : `--auto` = scrape + pipeline complet (+ publication) |
| `vf_scrape.py` | Scraping « partout » multi-étages, scoring **popularité de la vidéo**, anti-réutilisation **permanente**, **détection stricte d'overlays** |
| `vf_download.py` | Téléchargement full source (best ≤1080p) via yt-dlp |
| `vf_transcribe.py` | Whisper (faster-whisper) sur audio 16 kHz, par chunks de 5 min |
| `vf_analyze.py` | Choix du moment viral — chaîne LLM Gemini → OpenAI → modèle open-source local (Ollama), heuristique en dernier recours |
| `vf_tts.py` | Voix narration (edge-tts, voix US crédible) |
| `vf_sync.py` | **v3 — synchro parfaite** : trim du silence de tête mesuré, mapping des WordBoundary TTS vers le clip, **QA en boucle fermée**, fallback alignement Whisper |
| `vf_music.py` | Fond musical « Deep Storyteller » généré (aucune licence à gérer) |
| `vf_meta.py` | Titre/description/tags/commentaire (LLM auto / gabarits) + extraction du **hook** |
| `vf_captions.py` | Sous-titres karaoké ASS (libass) + **carte HOOK** plein cadre dans les 2 premières secondes |
| `vf_edit.py` | Rendu final ffmpeg : crop 9:16 + blur + mixage audio + **watermark** |
| `vf_brand.py` | Watermark PNG de la chaîne (police Montserrat incluse) |
| `vf_thumbnail.py` | **v3 — miniature auto** : meilleure frame (netteté/contraste mesurés) + titre d'accroche + marque |
| `vf_upload.py` | Publication API YouTube : upload **directement public**, vérif pays US, playlist, commentaire épinglé, sous-titres, **miniature personnalisée** |
| `vf_schedule.py` | Scheduler « jamais rater une heure » + `--now` (test immédiat) + `--rescue` |
| `vf_config.py` | Config defaults + `viralforge.toml` + overrides env (zéro secret dans le repo) |

## Optimisation « algorithme YouTube » (v3)

Ce que le pipeline fait désormais sur chaque vidéo pour maximiser les signaux
de classement Shorts (rétention, complétion, CTR, clarté du sujet) :

- **Hook à l'écran dès la 1re seconde** : grande carte texte (style HOOK jaune
  fluo, au-dessus des sous-titres) pendant les ~2 premières s — le texte à
  l'écran dans les 3 premières secondes est le signal de sujet le plus fort
  pour Shorts, et le hook visuel protège le début de la courbe de rétention ;
- **aucun temps mort** : la durée finale = **voix réelle + 0.5 s de respiration**
  (`end_pad`) — jamais plus court (sous-titres coupés), jamais de queue
  muette qui fait chuter le taux de complétion ; si la voix dépasse le clip,
  le clip est **re-coupé plus long** automatiquement ;
- **durées courtes** : la cible min est ramenée à ~80 % de `min_sec` — un Short
  < 35 s se termine plus souvent qu'un 55 s (complétion = signal n°1) ;
- **titre ≤ 70 caractères**, mot-clé principal dans les 40 premiers (troncature
  du feed + CTR) ;
- **miniature personnalisée** uploadée à chaque publication (frame la plus
  nette/contrastée mesurée + titre d'accroche + marque) — utilisée par le feed
  Shorts et la recherche ;
- **sous-titres uploadés** (.srt) en plus du karaoké gravé (indexation) ;
- **boucle propre** : le pad de fin court se raccorde visuellement au début
  (re-watch = rétention boostée, signal fort).

Tous les seuils sont dans `viralforge.toml` (`[pipeline]` : `t0`,
`sync_lead_keep`, `sync_tolerance`, `end_pad`, `hook_*`) et `[thumbnail]`.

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

## Audience US 100/100 (chaque detail)

- **Orthographe americaine forcee partout** (`vf_us.americanize`) : le script VO
  (avant TTS), les captions karaoké, la hook card, le titre, la description, les
  tags et le commentaire epingle sont normalises couleur->color, realise->realize,
  whilst->while, metres->meters, maths->math... Une seule orthographe britannique
  a l'ecran = signal non-US pour le viewer americain ; c'est structurellement
  impossible desormais.
- **Prompts LLM verrouilles US** : AMERICAN English only + unites imperiales
  en priorite quand la source les donne (jamais de conversion inventee).
- **Anti-doublon de titres structurel** (`data/used_titles.json`, commite par le
  CI) : un titre deja publie ne peut JAMAIS revenir — regeneration LLM puis
  suffixe thematique jusqu'a unicite ; la quality gate refuse tout doublon.
- Upload en-US (`defaultLanguage` + `defaultAudioLanguage`), voix TTS en-US,
  sources anglophones US-filtrees, publication aux heures de soirée US,
  verrou geo US fail-closed avant chaque upload.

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

## Moteurs LLM : Gemini → OpenAI → 100 % local (fallback ouvert)

Le packaging (titre/description/tags/commentaire) et la détection du moment
utilisent une **chaîne de providers** avec bascule automatique :

1. **Gemini** — clé lue par `vf_common.gemini_key()` : d'abord le fichier
   `gemini_key.txt` (racine du repo, **git-ignoré** ; une ligne
   `GEMINI_API_KEY=...` fonctionne aussi), sinon la variable d'environnement
   `GEMINI_API_KEY`. Le fichier **prime sur l'env** : une vieille clé env
   périmée ne peut plus casser la production. Clés `AIza...` ET `AQ...`
   acceptées (auth vérifiée en direct : `?key=` et `x-goog-api-key`).
2. **OpenAI** — `OPENAI_API_KEY` (secours).
3. **Modèle open-source local** — serveur Ollama sur
   `http://127.0.0.1:11434` (aucune clé, aucun quota, aucune donnée envoyée) :

```
winget install Ollama.Ollama        # une fois
ollama pull gemma3:4b               # open weights (~3.3 Go, multimodal)
```

Un provider qui échoue de façon fatale (clé rejetée, quota épuisé 429) est
**écarté pour tout le reste du run** et la chaîne passe automatiquement au
suivant — un quota Gemini brûlé ne dégrade plus la production.

Le CI GitHub Actions fait pareil : le workflow installe Ollama + `gemma3:4b`
sur le runner US (seulement quand une fenêtre est réellement servie, jamais
quand elle est skipée) et injecte `GEMINI_API_KEY` depuis les secrets du
repo — le packaging LLM et son secours local sont donc actifs en production.

Config (`viralforge.toml`, section `[llm]`) : `local_enabled`,
`local_base_url`, `local_model` (`gemma3:4b` par défaut), `local_timeout_s`,
`local_keep_alive` (`30m` : le modèle reste chargé en RAM entre les appels
d'un même run au lieu d'être rechargé du disque) et `local_num_predict`
(`900` : plafonne les modèles « thinking » qui ruminent indéfiniment sur CPU).
Overrides env : `VF_LOCAL_LLM_URL`, `VF_LOCAL_LLM_MODEL`,
`VF_LOCAL_LLM_TIMEOUT_S`, `VF_LOCAL_LLM_NUM_PREDICT`,
`VF_LOCAL_LLM_DISABLE=1`.

## Configuration

Tout est dans `viralforge.toml` (commenté). Les valeurs par défaut du code
suffisent. Overrides utiles en CI : `VF_UPLOAD_PROXY` (proxy US),
`VF_GEO_CHECK=strict`, `VF_POST_HOURS=0,1,2,21,22,23`,
`VF_CLIENT_SECRETS` / `VF_TOKEN_FILE` (chemins).

Aucun secret n'est versionné : `client_secret.json` / `token.json` sont
détectés automatiquement (install AutoPipe locale, racine du repo, ou chemins
de config) ; les clés LLM restent dans l'environnement
(`GEMINI_API_KEY` / `OPENAI_API_KEY`) ou dans `gemini_key.txt` git-ignoré
(le fichier prime sur l'env — voir « Moteurs LLM » ci-dessus).

## Fichiers d'état (`data/`, commités par le CI)

- `schedule_state.json` — compteur du jour + fenêtres servies (anti-doublon)
- `pending_publish.json` — contrat de la fenêtre en cours (vidéo + metadata)
- `last_publish.json` — dernière publication réussie
- `used_videos.json` — mémoire anti-réutilisation **permanente** des sources
- `used_titles.json` — mémoire anti-doublon **permanente** des titres publiés
  (titres normalisés sans emoji : « 💰 X » et « 🍽️ X » = le même titre)
- `scrape_report.json` — détail du dernier scraping (top candidats + scores)
- `channel_identity.json` — identité de chaîne résolue (watermark + signatures)
- `last_production.json` — descriptif de la dernière vidéo produite
- `movie_cursor.json` / `movie_runs.json` — v5 : curseur de rotation du
  classement films + cooldown par film (record_movie_run après chaque rendu OK)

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


## Cerveau autonome (vf_learn) + effets de retention

Le bot apprend tout seul, sans aucune intervention humaine :

- **Harvest** : `vf_learn.py` scrape (yt-dlp, zero quota API) les top Shorts ACTUELS de
  la niche (region US, anglais) et en distille les patterns gagnants (longueur de
  titre medienne, taux d'emoji/questions/nombres, chaines qui gagnent en boucle)
  -> `data/knowledge.json`.
- **Mesure de nos propres videos** : chaque video publiee est enregistree
  (`data/performance.json`, chemins scheduler ET publish direct, idempotent) et ses
  vues/likes/commentaires remontes via yt-dlp metadata (ZERO quota YouTube API).
- **Lecons basees sur des preuves** : comparees par groupe (titre question vs
  declaratif, LLM vs heuristique, duree) uniquement avec >= 2 echantillons et un
  ecart > 20 % -> `data/lessons.json`. Additives, jamais effacees = jamais de regression.
- **Guidance injectee partout** : le texte appris est ajoute a CHAQUE prompt LLM
  (packaging + commentary) -> chaque nouvelle video est produite par un bot qui sait
  ce qui a deja marche (et ce qui a echoue).
- **Effets de retention** (recherche 2026 sur les Shorts, appliques a TOUTES les
  videos, config `[edit]`) : punch-in zoom lent (`zoompan`), color pop
  (`eq=saturation=1.16:contrast=1.05`), vignette — appliques AVANT les sous-titres
  pour un texte toujours net. Changeables dans `viralforge.toml`, jamais en silence.
- Etape CI `Cerveau` (continue-on-error) dans `viralforge.yml` et `tg-commander.yml` ;
  `data/knowledge.json`, `data/lessons.json`, `data/performance.json` sont committees
  a la fin de chaque run = memoire PERMANENTE, le bot ne repart jamais de zero.
- Garde de fraeicheur : le scraping ne se relance que si la connaissance a > 20 h ;
  `VF_LEARN=0` desactive tout (tests), et aucun echec du cerveau ne bloque une production.
