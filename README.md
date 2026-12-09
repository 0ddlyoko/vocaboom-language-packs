# Packs de langue Vocaboom

Ce dépôt héberge les packs de reconnaissance vocale du mod Minecraft **Vocaboom**.
Chaque pack contient un modèle [Vosk](https://alphacephei.com/vosk/models) officiel, qui tourne hors ligne sur le PC du joueur.

- `manifest.json` : le catalogue lu par le mod, à l'adresse
  `https://raw.githubusercontent.com/0ddlyoko/vocaboom-language-packs/main/manifest.json`.
- Les ZIP des packs ne sont **pas** dans Git : ils sont attachés aux releases GitHub.
- `packs.json` : la liste des packs voulus. **C'est le seul fichier à modifier.**
- `tools/packs.py` : construit les packs à partir des modèles Vosk et met à jour le manifest.
  Python 3.8 ou plus, bibliothèque standard seulement (Linux, macOS, Windows).

## Contenu d'un pack

```text
pack.json         id, variant, version, engine "vosk", nom et adresse du modèle
dictionary.json   {"schema_version": 1, "language": "<locale>", "aliases": []}
model/            le modèle Vosk, fichiers inchangés
LICENSES/         Apache-2.0.txt + NOTICE.txt (nom et source du modèle)
```

Le dictionnaire est volontairement vide : les listes de mots sont dans le mod.

## Ajouter une langue

**Depuis GitHub, sans rien installer** : onglet *Actions* → *Add a language* → *Run workflow*, choisir la langue et la
variante (`small` ou `normal`), valider. Ou en ligne de commande :

```bash
gh workflow run add-language.yml --repo 0ddlyoko/vocaboom-language-packs -f language="de · Deutsch" -f variant=small
```

L'action vérifie que Vosk propose un modèle Apache-2.0 pour cette langue, commite `packs.json` sur `main`, puis lance
elle-même le workflow *Release* (un commit fait par une action ne relance pas les autres workflows). Pour une langue
absente de la liste : champ « Autre code langue Vosk » (+ « Locale Minecraft »). En local, même chose avec
`python tools/packs.py want de --variant small`.

**À la main** : ajouter une ligne dans `packs.json`, commiter, pousser, puis lancer le workflow *Release*
(onglet *Actions* → *Release* → *Run workflow*) : un push seul ne construit rien.

```json
[
  {"lang": "fr", "variant": "small"},
  {"lang": "de", "variant": "normal"}
]
```

- `lang` est le **code Vosk** (colonne `lang` de
  [model-list.json](https://alphacephei.com/vosk/models/model-list.json)) : `fr`, `en-us`, `de`, `es`, `it`, `pt`, `ru`, `nl`,
  `cn`, `ja`, `ko`, `pl`, `ua`, `tr`… La table `LANGUAGES` de `tools/packs.py` donne la locale Minecraft (`cn` → `zh_cn`).
  Pour une autre locale, ou un code absent de la table : `"locale": "xx_yy"`.
- `variant` : `small` (modèle `small` de Vosk) ou `normal` (modèle `big`).
- Par défaut, le modèle non obsolète **le plus récent** du bon type qui fait moins de 2 Gio.
  `"model": "<nom exact>"` force un modèle précis.
- Un modèle dont la licence, sur la page des modèles Vosk, n'est pas « Apache 2.0 » est **refusé**.
- Retirer une ligne retire le pack du catalogue (la release déjà publiée reste sur GitHub).

## Ce que fait le workflow *Release*

Lancé par *Add a language* ou à la main (onglet *Actions*), il exécute `python tools/packs.py release`, qui :

1. calcule la version suivante (voir plus bas) ;
2. pour chaque ligne de `packs.json`, choisit le modèle Vosk et vérifie sa licence ;
3. **saute** un pack si le manifest a déjà une entrée construite avec le même modèle et que son `download_url`
   répond bien (HTTP 200) ; sinon le construit dans `dist/` sous la nouvelle version ;
4. retire du manifest les packs qui ne sont plus dans `packs.json` ;
5. rejoue tous les contrôles du mod (comme `check`) et n'écrit rien en cas d'erreur.

Si un pack a été construit, le workflow crée la release GitHub `vX.Y.Z` avec les ZIP, **puis** commite `manifest.json`
(`[skip ci]`) : les ZIP existent toujours avant que le catalogue les annonce. Si rien n'a changé, il ne fait rien.
Les ZIP et les SHA-256 du manifest viennent donc toujours du même run.
Aucun workflow ne tourne au push : rien ne se passe tant qu'on ne lance pas une action.
`packs.json` est vide au départ ; la première langue ajoutée part en **v1.0.0**.

## Numéro de version

- Une release = un tag `vX.Y.Z`, et tous les packs construits dans ce run ont la version `X.Y.Z`.
- Version suivante = la plus haute version trouvée dans `manifest.json` et dans les tags Git, patch + 1
  (`1.0.0` → `1.0.1` → `1.0.2`…). Sans aucun pack ni tag : `1.0.0`.
- Un pack sauté garde sa version et son ancien tag : `fr_fr` peut rester en 1.0.0 pendant que `de_de` passe en 1.0.3.
- Un tag déjà publié n'est jamais réutilisé, donc une adresse de téléchargement ne change jamais de contenu
  (même adresse + autre SHA-256 = installation refusée chez les joueurs).

## Côté joueurs

Le mod ne met **rien** à jour tout seul : un joueur garde le pack qu'il a installé.
Quand le catalogue annonce une autre version de son pack, le mod affiche « Mettre à jour vers X.Y.Z »
dans l'écran des langues, et le nouveau pack n'est téléchargé que s'il clique.
Les anciennes releases restent sur GitHub : un pack installé ne casse pas quand une nouvelle version sort.

## En local

```bash
python tools/packs.py self-test   # tests hors ligne de l'outil
python tools/packs.py check       # rejoue les contrôles du mod sur manifest.json et dist/*.zip
python tools/packs.py release     # comme la CI : construit dans dist/ et modifie manifest.json (ne publie rien)
```

Les téléchargements Vosk sont gardés dans `cache/` (MD5 vérifié), les ZIP dans `dist/` (ignorés par Git).
Reconstruire le même modèle à la même version donne exactement le même ZIP.
Ne pas commiter un `manifest.json` produit en local : c'est la CI qui publie les ZIP et le manifest ensemble.

Vérifier un lien : `curl -sIL <download_url> | grep -iE '^HTTP|^content-length'`
doit finir par `200` et la taille `archive_size` du manifest.
GitHub refuse les fichiers de 2 Gio ou plus.

## Comment le mod l'utilise

1. Au démarrage, le mod télécharge `manifest.json` (il n'a plus de catalogue écrit dans son code).
   Un catalogue vide ou illisible est affiché comme « hors ligne » ; les packs installés restent utilisables.
2. Il garde les variantes valides : id de langue `[a-z]{2,3}_[a-z0-9]{2,8}`, `archive_size` entre 1 octet et 2 Gio,
   `sha256` de 64 caractères hexadécimaux, `download_url` en https.
   Une clé obligatoire absente fait rejeter **tout** le catalogue.
3. À l'installation : téléchargement, contrôle de la taille exacte et du SHA-256, extraction (chemins sûrs, 12 Gio au plus),
   puis contrôle des fichiers obligatoires, de `pack.json` (`id`, `version`, `variant`, `engine`) et de `dictionary.json`.
   Le pack va dans `config/vocaboom/language-packs/<locale>/`.
4. Aucune mise à jour automatique (voir « Côté joueurs »).

## Licences

- Outils et fichiers de ce dépôt : MIT, voir `LICENSE`.
- Chaque pack contient un modèle Vosk publié par Alpha Cephei sous **licence Apache-2.0**.
  Le texte de la licence et une NOTICE (nom et source du modèle) sont dans le dossier `LICENSES/` de chaque ZIP.
  `tools/Apache-2.0.txt` est le texte officiel d'apache.org.
