# Packs de langue Vocaboom

Ce dépôt héberge les packs de reconnaissance vocale du mod Minecraft **Vocaboom**.
Chaque pack contient un modèle [Vosk](https://alphacephei.com/vosk/models) officiel, qui tourne hors ligne sur le PC du joueur.

- `manifest.json` : le catalogue lu par le mod, à l'adresse
  `https://raw.githubusercontent.com/0ddlyoko/vocaboom-language-packs/main/manifest.json`.
- Les ZIP des packs ne sont **pas** dans Git : ils sont attachés aux releases GitHub.
- `tools/packs.py` : construit les packs à partir des modèles Vosk et met à jour le manifest.
  Python 3.8 ou plus, bibliothèque standard seulement (Linux, macOS, Windows).

## Packs disponibles

| Locale | Variante | Modèle Vosk | Release |
|---|---|---|---|
| `fr_fr` | small | `vosk-model-small-fr-0.22` | v1.0.0 |
| `en_us` | small | `vosk-model-small-en-us-0.15` | v1.0.0 |

## Contenu d'un pack

```text
pack.json         id, variant, version, engine "vosk", nom et adresse du modèle
dictionary.json   {"schema_version": 1, "language": "<locale>", "aliases": []}
model/            le modèle Vosk, fichiers inchangés
LICENSES/         Apache-2.0.txt + NOTICE.txt (nom et source du modèle)
```

Le dictionnaire est volontairement vide : les listes de mots sont dans le mod.

## Ajouter une langue

```bash
python tools/packs.py add de --variant small --release v1.1.0    # télécharge, vérifie le MD5, construit dist/vocaboom-de_de-small-1.1.0.zip, met à jour manifest.json
python tools/packs.py add fr --variant normal --release v1.1.0   # même chose avec le gros modèle (1,4 Go à télécharger)
python tools/packs.py check                                      # rejoue tous les contrôles du mod sur manifest.json et dist/*.zip
```

- Le premier argument est le **code Vosk** (colonne `lang` de
  [model-list.json](https://alphacephei.com/vosk/models/model-list.json)) : `fr`, `en-us`, `de`, `es`, `it`, `pt`, `ru`, `nl`,
  `cn`, `ja`, `ko`, `pl`, `ua`, `tr`… La table `LANGUAGES` de `tools/packs.py` donne la locale Minecraft (`cn` → `zh_cn`).
  Sinon, ou pour une autre locale : `--locale xx_yy`.
- L'outil prend le modèle non obsolète **le plus récent** du bon type (`small` → `small`, `normal` → `big`) qui fait moins de 2 Gio.
  `--model <nom exact>` force un modèle précis.
- Il **refuse** un modèle dont la licence, sur la page des modèles Vosk, n'est pas « Apache 2.0 ».
- `--release vX.Y.Z` choisit le tag (défaut : la constante `RELEASE` en haut de `tools/packs.py`).
  La version du pack est ce tag sans le `v`.
- Les téléchargements sont gardés dans `cache/`, les ZIP construits dans `dist/` (ignorés par Git).
  Reconstruire le même modèle donne exactement le même ZIP (même SHA-256).
- `python tools/packs.py self-test` lance les tests hors ligne de l'outil.

**Règle d'or** : ne jamais republier un contenu différent sous un tag déjà publié.
Même adresse + autre SHA-256 = installation refusée chez les joueurs.
Pour une nouvelle construction, changer `RELEASE` ou passer `--release`.
Les packs qu'on ne reconstruit pas gardent leur entrée et leur ancien tag dans le manifest.

## Publier

**Première fois** (le dépôt GitHub est vide, une release a besoin d'un commit) :

```bash
python tools/packs.py check
git push -u origin main
gh release create v1.0.0 dist/*-1.0.0.zip --repo 0ddlyoko/vocaboom-language-packs \
  --title "Language packs v1.0.0" \
  --notes "fr_fr small et en_us small. Modèles Vosk (Alpha Cephei), Apache-2.0 : voir LICENSES/ dans chaque ZIP."
```

Pour la v1.0.0, publier les ZIP construits en local : ce sont exactement ceux que le catalogue de secours du mod attend.

**Ensuite, avec GitHub Actions** (rien à installer) : onglet *Actions* → *Add or rebuild a pack* → *Run workflow*,
ou en ligne de commande :

```bash
gh workflow run add-pack.yml --repo 0ddlyoko/vocaboom-language-packs -f language=de -f variant=small -f release=v1.1.0
```

Le workflow construit le ZIP depuis le modèle Vosk officiel, rejoue `check`, l'ajoute à la release (créée si besoin ;
il refuse d'écraser un ZIP déjà publié), puis commite `manifest.json`. Le workflow *Check* tourne à chaque push.

**Ensuite, à la main** : d'abord la release, puis le manifest (les ZIP doivent exister avant que le catalogue les annonce) :

```bash
python tools/packs.py check
gh release create v1.1.0 dist/*-1.1.0.zip --repo 0ddlyoko/vocaboom-language-packs \
  --title "Language packs v1.1.0" --notes "…"
git add manifest.json README.md && git commit -m "Add de_de small" && git push
```

Vérifier un lien : `curl -sIL <download_url> | grep -iE '^HTTP|^content-length'`
doit finir par `200` et la taille `archive_size` du manifest.
GitHub refuse les fichiers de 2 Gio ou plus.

## Comment le mod l'utilise

1. Au démarrage, le mod charge son catalogue de secours (écrit dans son code), puis télécharge `manifest.json`.
   S'il y arrive, le catalogue en ligne remplace le secours.
2. Il garde les variantes valides : id de langue `[a-z]{2,3}_[a-z0-9]{2,8}`, `archive_size` entre 1 octet et 2 Gio,
   `sha256` de 64 caractères hexadécimaux, `download_url` en https.
   Une clé obligatoire absente fait rejeter **tout** le catalogue.
3. À l'installation : téléchargement, contrôle de la taille exacte et du SHA-256, extraction (chemins sûrs, 12 Gio au plus),
   puis contrôle des fichiers obligatoires, de `pack.json` (`id`, `version`, `variant`, `engine`) et de `dictionary.json`.
   Le pack va dans `config/vocaboom/language-packs/<locale>/`.
4. Aucune mise à jour automatique : un joueur déjà équipé garde son pack.

Quand une valeur du manifest change, mettre aussi à jour le catalogue de secours du mod
(`loadFallbackCatalog()` dans `LanguagePackManager.kt`).

## Licences

- Outils et fichiers de ce dépôt : MIT, voir `LICENSE`.
- Chaque pack contient un modèle Vosk publié par Alpha Cephei sous **licence Apache-2.0**.
  Le texte de la licence et une NOTICE (nom et source du modèle) sont dans le dossier `LICENSES/` de chaque ZIP.
  `tools/Apache-2.0.txt` est le texte officiel d'apache.org.
