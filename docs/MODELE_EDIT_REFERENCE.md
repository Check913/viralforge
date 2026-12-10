# Modèle d'édition de référence — analyse et matrice de variances

Source analysée : `he gives his heart to save her🔥 | Hope movie | #edit #movie #clips #shorts`
— chaîne **hose editz** (`UCegdN-XAZy7LDQ1X9BR4i3A`), publiée le **2026-10-17**,
**50 s**, **1 876 422 vues**, **40 136 likes**, **420 commentaires**.

Ce document ne décrit pas « ce qui marche sur Shorts » en général : il décrit **ce
fichier précis**, mesuré, puis généralisé en règles utilisables. Chaque chiffre
est soit **mesuré** (ffprobe / ffmpeg ebur128 / OpenCV / OCR / Shazam / yt-dlp),
soit **déduit** — et c'est écrit à chaque fois.

---

## 1. Le film : *Hope* (2026)

| Élément | Valeur | Statut |
|---|---|---|
| Titre | **Hope** | confirmé par la description de la vidéo source (« 🎬 HOPE (Movie) ») |
| Réalisation | Na Hong-jin | métadonnées publiques |
| Sortie | septembre 2026 | cohérent avec une publication le 2026-10-17 |
| Classification | R, 2 h 40 | métadonnées publiques |
| Distributeur | Neon | métadonnées publiques |
| Intrigue | village de « Hope Harbor », créature | métadonnées publiques |

**Preuve visuelle : non obtenue, et il faut le dire.** Un appariement SIFT
normalisé (CLAHE + variantes de recadrage + homographie RANSAC) entre les images
de l'edit et la bande-annonce officielle donne au mieux **19 inliers sur 153
images testées, 8 images ≥ 15 inliers, 0 ≥ 20**, avec des timestamps de
bande-annonce **incohérents** (54,05 / 19,02 / 27,03 / 79,08 / 102,1 s). Un vrai
match produirait un **cluster temporel** : plusieurs images consécutives de
l'edit pointant vers des instants consécutifs du film. Ici, rien. Conclusion :
le score est au niveau du bruit.

Cette absence de match **ne réfute pas** l'identité du film, pour une raison de
méthode : un edit est taillé **dans le film**, pas dans sa bande-annonce — les
plans du climax n'y figurent généralement pas. La preuve visuelle exigerait une
copie du film comme référence, pas un trailer. L'identité repose donc sur les
métadonnées, la date et la description ; elle est **crédible mais non prouvée
image par image**.

## 2. Anatomie mesurée du fichier

| Axe | Valeur mesurée |
|---|---|
| Conteneur | MP4, `Lavf62.12.102`, 19 881 386 octets |
| Image | **1080×1080 (1:1)**, h264 `yuv420p`, **60 fps**, 3 019 images |
| Audio | **Opus** 48 kHz stéréo, 121 974 bps |
| Flux annexe | PNG 1280×720 en pièce jointe (cover) |
| Durée | **50,354 s** |
| Bitrate vidéo | 2 942 219 bps |
| Loudness | **−9,68 LUFS**, **+0,94 dBTP**, LRA 6,30 |
| Coupes | **21** |
| Hook texte | `ONLY MEN CAN DO THIS`, **0,00 → 8,40 s** |
| Watermark | `HOSE_EDITZ`, haut-gauche, **x=14 y=18, h=50**, 0,0 → 50,2 s |
| Dialogue | **aucun** (0 segment de parole détecté) |
| Sous-titres incrustés | **aucun** |
| Musique | **« Kamine (Remix) » — Serg Miller**, Electronica, BPM 156,58 |
| Colorimétrie | saturation 35,9 · contraste 65,6 · noirs p2 16,6 · R/B 0,906 |

---

## 3. Les sept décisions d'édition, décodées

### 3.1 Trouver « la meilleure partie » du film

Ce que la référence fait, tel qu'on peut le mesurer : elle **ouvre lentement**
(le premier plan tient **3,75 s**, le deuxième **10,78 s**), elle **accélère au
milieu** (coupes toutes les 2–4 s entre 19 et 34 s), et elle **termine en
rafale** (coupes sous la seconde après 40,9 s). C'est une courbe de tension, pas
un montage uniforme. La partie choisie est donc un **segment de climax de fin de
film**, pas un extrait du début.

Règles opérationnelles pour n'importe quel film :

1. **Le climax est statistiquement dans le dernier acte.** Chercher en priorité
   les 25 dernières minutes, puis élargir.
2. **Score multi-signal**, pas un seul critère : énergie audio (RMS par 0,5 s),
   densité de coupes (diff d'images), mouvement, présence de visages,
   densité de dialogue. Un plan fort cumule plusieurs pics.
3. **Signal le plus fiable et le plus sous-utilisé : la courbe « most replayed »**
   de YouTube (heatmap yt-dlp). C'est le comportement réel du public sur ce film
   précis — donc la meilleure approximation de « la scène que les gens
   rejouent ». Le moteur l'exploite déjà (`vf_scenes._replay_curve`).
4. **Ancrage par réplique** : si une phrase du film est devenue virale
   (Wikiquote, fan intel), la scène qui la contient est un point d'entrée
   quasi certain — à condition que la source ait réellement du dialogue (voir le
   garde-fou ajouté : une source « Full Movie » muette doit être rejetée).
5. **Interdiction de réutilisation** : une fenêtre déjà publiée est bannie
   définitivement, sinon le bot se cannibalise.

### 3.2 Choisir le morceau

La musique n'est pas un fond sonore : dans cette vidéo, **elle est la seule
bande-son** (aucun dialogue, aucune voix off). Le morceau est un **remix
électronique à 156,58 BPM**, publié sur les plateformes et identifiable par
Shazam (`682288908`) — donc **un titre qui existe et circule**, pas une
composition originale. Le choix suit la logique « son connu + tempo rapide +
montée », qui est le standard des edits de films.

Règle : partir d'un **pool de titres populaires réels** (classements, pas
d'improvisation), filtrer sur tempo élevé, et **créditer** l'artiste.

### 3.3 Le rythme : alignement de section, pas de grille

Résultat contre-intuitif et important : **les coupes ne sont pas calées sur les
beats.** À 156,58 BPM (beat = 0,3832 s), l'erreur moyenne coupe→beat est de
**92,5 ms**, seulement **10 %** des coupes tombent à ±50 ms, **67 %** à ±100 ms,
contre **282 ms** pour un placement aléatoire. Autrement dit : mieux que le
hasard, très loin d'une grille.

Traduction : le monteur **suit les sections musicales** (montée, drop, silence),
et laisse les coupes respirer à l'intérieur. Un montage rigoureusement
quantifié à la milliseconde sonnerait mécanique et trahirait le modèle.

### 3.4 Le hook

**8,40 s à l'écran**, soit **17 % de la durée totale** — cinq fois plus long que
le réflexe habituel de 2 s. Position : `y=610` sur 1080 de haut (0,565 de la
hauteur), taille 29 px. C'est un texte **court, affirmatif, sans contexte**
(« ONLY MEN CAN DO THIS »), qui crée une question immédiate.

Règle : le hook doit **survivre à la première seconde de scroll** et rester
assez longtemps pour être lu deux fois. Un hook de 2 s est gaspillé.

### 3.5 Le watermark

**Permanent** (0,0 → 50,2 s), **haut-gauche**, collé à **14 px du bord et 18 px
du haut**, hauteur 50 px, texte en capitales. 242 échantillons sur 251 le
détectent : il ne clignote pas, il n'anime pas, il ne bouge pas. Il ne sert pas
à protéger le fichier (un recadrage le supprime) mais à **installer un nom** :
le spectateur lit la marque 50 secondes durant.

L'OCR relève des variantes (`HOSEEDITZ` 161, `HOSEEDIT` 16, `HOSEEDTZ` 7…) :
c'est du bruit de reconnaissance, pas un changement de texte.

### 3.6 Le master audio

**−9,68 LUFS intégré, +0,94 dBTP, LRA 6,30.** C'est un master **fort**, très
au-dessus de la norme plateforme (−14 LUFS), et qui **clippe volontairement**
(true peak positif). Sur un téléphone, dans un flux, il domine.

Le vrai peak positif est le détail qui distingue un edit « fait par quelqu'un
qui écoute au casque » d'un export normalisé : le limiteur est poussé jusqu'à
l'écrêtage inter-échantillon.

### 3.7 Les transitions

Mesuré : la queue (40,9 → 50 s) contient des **rampes de luminance rapides**
(noir/blanc) détectées par le filtre de scène aux instants 39,517 / 39,550 /
43,783 / 48,95 / 49,7. Le reste du montage est en **coupes franches**.

Donc : pas de transitions « douces » partout — des **coupes sèches** comme
langage principal, et des **flashs** réservés à la fin, pour marquer
l'accélération. Les plans ne sont pas « coupés au hasard » : ils sont coupés sur
un **mouvement lisible** (le sujet est déjà en action au premier frame du plan
suivant), ce qui est la condition pour qu'une coupe sèche ne soit pas ressentie
comme une erreur.

---

## 4. Matrice de variances

Pour chaque axe : la valeur de la référence, la plage que le genre tolère, et
l'écart avec notre rendu actuel. Une valeur hors plage n'est pas « interdite » —
elle est **un choix qu'il faut assumer**.

| Axe | Référence | Plage du genre | Bot actuel |
|---|---|---|---|
| Format | 1:1 · 1080×1080 | 9:16 · 1:1 · 4:5 | 9:16 · 1080×1920 |
| Cadence | 60 fps | 24 / 30 / 60 | 30 fps |
| Durée | 50,4 s | 22 – 60 s | 28–45 s |
| Coupes | 21 | 14 – 30 | 17 (montage) |
| Plan d'ouverture | 3,75 s | 1,5 – 4,5 s | 1,6 s (hook) |
| Plan de sortie | 0,35 s | 0,20 – 0,80 s | 1,2 s (outro stills) |
| Hook à l'écran | 8,4 s | 1,5 – 9,0 s | 2,2 s |
| Position hook | 0,565 de la hauteur | 0,40 – 0,72 | 880/1920 = 0,458 |
| Watermark | haut-gauche | haut-gauche / haut-centre / bas-droite | haut-gauche |
| Marge haute WM | 18 px | 12 – 300 px | 260 px |
| Hauteur WM | 50 px | 34 – 90 px | ~46 px |
| Loudness | −9,7 LUFS | −14 → −8 | **−14 LUFS** |
| True peak | +0,9 dBTP | −1,5 → +0,9 | −1,3 dBTP |
| LRA | 6,3 | 4 – 11 | 9 |
| Sync musicale | section | off / section / rigide | grille (fit_shots_to_grid) |
| Sous-titres incrustés | aucun | oui / non | **oui (anglais, mot-à-mot)** |
| Dialogue | aucun | oui / non | oui (extraits parlés) |
| Saturation | 35,9 | 25 – 80 | ×1,15 (plus saturé) |
| Noirs (p2) | 16,6 | 0 – 20 | non mesuré |
| BPM | 156,6 | libre | pool tendance (variable) |

**Les deux écarts assumés, et pourquoi :**

- **Le format.** La référence est carrée, donc affichée avec des bandes sur
  YouTube Shorts. Notre chaîne est en 9:16 plein écran : c'est un avantage de
  surface, pas une erreur. Le carré reste disponible (`--style ref`).
- **Les sous-titres.** La référence n'en a aucun — elle n'a **aucun dialogue**,
  donc rien à sous-titrer. Notre version en a, et c'est un choix explicite : ils
  doivent être **en anglais et synchronisés mot à mot** (`vf_sync.whisper_align`
  + `vf_captions.write_ass` en ASS karaoké). C'est le seul axe où nous devons
  être *meilleurs* que la référence, pas identiques.

---

## 5. Ce que le bot applique désormais

`vf_style.py` porte le profil mesuré (`REFERENCE`), la matrice (`VARIANCES`) et
la passe de rendu :

```
python bot.py <url> --movie "Hope" --style ref           # variante à côté
python bot.py <url> --movie "Hope" --style ref-publish   # la variante est publiée
```

La passe applique ce qui est **sûr après coup** : recadrage 1:1 réel (crop
centré, pas un écrasement), 60 fps, master **−9,7 LUFS / +0,9 dBTP / LRA 6,3**.

Le true peak positif est obtenu en deux temps, parce que `loudnorm` **refuse**
toute valeur hors de [−9, 0] : plafond légal à 0 dBTP, cible intégrée abaissée
d'autant, puis gain de +0,9 dB qui laisse l'écrêtage faire son travail — ce que
la référence fait à elle-même.

Ce que la passe **ne peut pas** faire après coup, et qui se règle en amont :
hook à 8,4 s (`hook_until`), watermark à 18 px du bord (`[brand] margin_y`),
densité de coupes (`[movies]`), queue en coupes rapides.

Vérification en bout de chaîne : `python vf_style.py --report --src <fichier>`
affiche les 8 axes observables et déclare les autres **n/a avec leur raison**,
pour qu'aucun axe ne passe « ok » par omission.

---

## 6. Ce qui reste ouvert

1. **Localisation de la scène dans le film** : impossible sans le film complet.
   Le repère disponible est l'instant dans l'edit, pas dans le métrage.
2. **Preuve visuelle de l'identité du film** : non obtenue (voir §1).
3. **Grade exact** : les métriques (sat 35,9 / p2 16,6 / R/B 0,906) décrivent la
   sortie, pas le réglage d'origine ; toute reproduction est une approximation
   par mesure, pas une copie du preset.
4. **Sélection du morceau** : Shazam identifie le titre, pas le raisonnement du
   monteur. La logique « titre populaire à tempo élevé » est une inférence
   raisonnable, pas une preuve.
