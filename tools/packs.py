#!/usr/bin/env python3
"""Build Vocaboom language packs from official Vosk models and keep manifest.json in sync.

  python tools/packs.py add fr --variant small [--locale fr_fr] [--model NAME] [--release v1.0.0]
  python tools/packs.py check
  python tools/packs.py self-test

The checks mirror LanguagePackManager.kt (parseCatalog, addParsedPack, install, extractVerified, validateInstalled).
"""
import argparse
import hashlib
import json
import re
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

RELEASE = "v1.0.0"
REPO = "0ddlyoko/vocaboom-language-packs"
MODEL_LIST_URL = "https://alphacephei.com/vosk/models/model-list.json"
MODELS_PAGE_URL = "https://alphacephei.com/vosk/models"

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "manifest.json"
DIST = ROOT / "dist"
CACHE = ROOT / "cache"
APACHE_LICENSE = Path(__file__).resolve().parent / "Apache-2.0.txt"

MAX_ARCHIVE = 2 * 1024 ** 3
MAX_EXTRACTED = 12 * 1024 ** 3
LOCALE_RE = re.compile(r"[a-z]{2,3}_[a-z0-9]{2,8}")
VARIANT_RE = re.compile(r"[a-z0-9_-]{2,16}")
SHA256_RE = re.compile(r"[a-fA-F0-9]{64}")
REQUIRED_FILES = ("pack.json", "dictionary.json", "model/am/final.mdl", "model/conf/mfcc.conf",
                  "model/conf/model.conf", "model/graph/phones/word_boundary.int")
ZIP_DATE = (2026, 1, 1, 0, 0, 0)
VOSK_TYPES = {"small": "small", "normal": "big"}

# Vosk language code -> (Minecraft locale, English name, native name)
LANGUAGES = {
    "fr": ("fr_fr", "French", "Français"),
    "en-us": ("en_us", "English (United States)", "English (US)"),
    "en-gb": ("en_gb", "English (United Kingdom)", "English (UK)"),
    "de": ("de_de", "German", "Deutsch"),
    "es": ("es_es", "Spanish", "Español"),
    "it": ("it_it", "Italian", "Italiano"),
    "pt": ("pt_br", "Portuguese (Brazil)", "Português (Brasil)"),
    "ru": ("ru_ru", "Russian", "Русский"),
    "nl": ("nl_nl", "Dutch", "Nederlands"),
    "cn": ("zh_cn", "Chinese (Simplified)", "简体中文"),
    "ja": ("ja_jp", "Japanese", "日本語"),
    "ko": ("ko_kr", "Korean", "한국어"),
    "pl": ("pl_pl", "Polish", "Polski"),
    "ua": ("uk_ua", "Ukrainian", "Українська"),
    "tr": ("tr_tr", "Turkish", "Türkçe"),
    "ca": ("ca_es", "Catalan", "Català"),
    "cs": ("cs_cz", "Czech", "Čeština"),
    "sv": ("sv_se", "Swedish", "Svenska"),
    "vn": ("vi_vn", "Vietnamese", "Tiếng Việt"),
}

# (texts language, variant) -> (description, hardware)
TEXTS = {
    ("fr", "small"): ("Reconnaissance légère et approximative, idéale pour les petits PC.",
                      "≈300 Mo de RAM · petits PC et Raspberry Pi"),
    ("fr", "normal"): ("Reconnaissance plus précise, modèle lourd réservé aux PC puissants.",
                       "Jusqu’à 16 Go de RAM · i7 ou Ryzen récent recommandé"),
    ("en", "small"): ("Lightweight, approximate recognition, ideal for low-end PCs.",
                      "≈300 MB of RAM · low-end PCs and Raspberry Pi"),
    ("en", "normal"): ("More accurate recognition, heavy model for powerful PCs.",
                       "Up to 16 GB of RAM · recent i7 or Ryzen recommended"),
}

NOTICE = """Vocaboom language pack: {locale} / {variant} / {version}

The model/ folder contains the Vosk speech recognition model "{name}",
published by Alpha Cephei (Vosk project) under the Apache License, Version 2.0
(full text in Apache-2.0.txt). Its files are redistributed unmodified, only moved
under model/.

Source: {url}
Model list: https://alphacephei.com/vosk/models
"""


def fetch(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "vocaboom-packs"}), timeout=60)


def file_hash(path, algorithm):
    digest = hashlib.new(algorithm)
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unsafe(name):
    """Path rule of extractVerified: blank, absolute, drive letter (':') or a '..' segment."""
    name = name.replace("\\", "/")
    return not name.strip() or name.startswith("/") or ":" in name or ".." in name.split("/")


def pick_model(models, lang, variant, name=None):
    """Return the exact --model, or the newest non-obsolete model of that language and type that fits under 2 GiB.

    Versions are compared numerically ("0.22" > "0.3"), hence the int tuple key.
    """
    if name:
        found = [m for m in models if m["lang"] == lang and m["name"] == name]
    else:
        found = [m for m in models if m["lang"] == lang and m["type"] == VOSK_TYPES[variant]
                 and m["obsolete"] == "false" and m["size"] < MAX_ARCHIVE]
    if not found:
        sys.exit(f"Aucun modèle Vosk pour lang={lang} variant={variant} model={name} (voir {MODELS_PAGE_URL}).")
    return max(found, key=lambda m: tuple(int(n) for n in re.findall(r"\d+", m["version"])))


def model_license(name):
    """Read the model's licence column on the Vosk models page (model-list.json has no licence field)."""
    with fetch(MODELS_PAGE_URL) as response:
        html = response.read().decode("utf-8")
    row = re.search(r">%s</a></td>(.*?)</tr>" % re.escape(name), html, re.S)
    cells = re.findall(r"<td>(.*?)</td>", row.group(1), re.S) if row else []
    return cells[-1].strip() if cells else "introuvable"


def download(model):
    """Download the Vosk zip into cache/ unless a copy with the right MD5 is already there."""
    CACHE.mkdir(exist_ok=True)
    path = CACHE / (model["name"] + ".zip")
    if path.exists() and file_hash(path, "md5") == model["md5"]:
        return path
    part = CACHE / (model["name"] + ".zip.part")
    print(f"Téléchargement de {model['url']} ({model['size_text']})")
    with fetch(model["url"]) as response, open(part, "wb") as out:
        done = 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            print(f"\r  {done * 100 // model['size']} %", end="", flush=True)
    print()
    if file_hash(part, "md5") != model["md5"]:
        part.unlink()
        sys.exit(f"MD5 incorrect pour {model['name']} : téléchargement supprimé.")
    part.replace(path)
    return path


def zip_entry(name, size=0):
    """Fixed date, mode and OS so that rebuilding the same model gives the same bytes (and SHA-256)."""
    info = zipfile.ZipInfo(name, ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o644 << 16
    info.file_size = size
    return info


def build_pack(vosk_zip, model, locale, variant, version, out_dir):
    """Repackage a Vosk zip (one root folder) as dist/vocaboom-<locale>-<variant>-<version>.zip, without root folder."""
    pack = {"id": locale, "variant": variant, "version": version, "engine": "vosk",
            "model": {"name": model["name"], "url": model["url"], "license": "Apache-2.0"}}
    dictionary = {"schema_version": 1, "language": locale, "aliases": []}
    notice = NOTICE.format(locale=locale, variant=variant, version=version, name=model["name"], url=model["url"])
    out_dir.mkdir(exist_ok=True)
    target = out_dir / f"vocaboom-{locale}-{variant}-{version}.zip"
    part = target.with_name(target.name + ".part")
    with zipfile.ZipFile(vosk_zip) as source, zipfile.ZipFile(part, "w") as out:
        files = sorted((i for i in source.infolist() if not i.is_dir()), key=lambda i: i.filename)
        if len({i.filename.split("/")[0] for i in files}) != 1 or any(
                unsafe(i.filename) or "/" not in i.filename for i in files):
            sys.exit(f"{vosk_zip} : archive Vosk inattendue (un seul dossier racine attendu).")
        out.writestr(zip_entry("pack.json"), json.dumps(pack, indent=2) + "\n")
        out.writestr(zip_entry("dictionary.json"), json.dumps(dictionary, indent=2) + "\n")
        out.writestr(zip_entry("LICENSES/Apache-2.0.txt"), APACHE_LICENSE.read_bytes())
        out.writestr(zip_entry("LICENSES/NOTICE.txt"), notice)
        for info in files:
            with source.open(info) as src, out.open(zip_entry("model/" + info.filename.split("/", 1)[1],
                                                             info.file_size), "w") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
    part.replace(target)
    return target


def check_manifest(manifest):
    """Replay parseCatalog/addParsedPack; return ({zip name: pack}, errors).

    The client silently drops a variant with a bad id/size/hash/url and rejects the whole catalogue when a
    required key is missing: both are errors here. Ids must already be in canonical (lower-case) form.
    """
    packs, errors, seen = {}, [], set()
    if manifest.get("schema_version") != 2 or not isinstance(manifest.get("languages"), list):
        return packs, ["manifest : schema_version 2 et une liste languages attendus"]
    for language in manifest["languages"]:
        locale = language.get("id")
        errors += [f"{locale} : {key} manquant" for key in ("id", "language", "native_name")
                   if not isinstance(language.get(key), str)]
        if not LOCALE_RE.fullmatch(str(locale)):
            errors.append(f"{locale} : id hors de [a-z]{{2,3}}_[a-z0-9]{{2,8}}")
        if not isinstance(language.get("variants"), list) or not language["variants"]:
            errors.append(f"{locale} : liste variants vide ou absente")
            continue
        for variant in language["variants"]:
            label, problems = f"{locale}/{variant.get('id')}", []
            problems += [f"{key} manquant" for key in ("id", "version", "download_url", "sha256")
                         if not isinstance(variant.get(key), str)]
            problems += [f"{key} doit être une chaîne" for key in ("name", "description", "hardware")
                         if key in variant and not isinstance(variant[key], str)]
            if "recommended" in variant and not isinstance(variant["recommended"], bool):
                problems.append("recommended doit être un booléen")
            if not VARIANT_RE.fullmatch(str(variant.get("id"))):
                problems.append("id de variante hors de [a-z0-9_-]{2,16}")
            size = variant.get("archive_size")
            if type(size) is not int or not 0 < size <= MAX_ARCHIVE:
                problems.append("archive_size hors de ]0, 2 Gio]")
            if not SHA256_RE.fullmatch(str(variant.get("sha256"))):
                problems.append("sha256 invalide")
            url = str(variant.get("download_url"))
            if urlparse(url).scheme != "https" or not urlparse(url).netloc or re.search(r"\s", url):
                problems.append("download_url doit être une URL https valide")
            if (locale, variant.get("id")) in seen:
                problems.append("variante en double")
            seen.add((locale, variant.get("id")))
            errors += [f"{label} : {problem}" for problem in problems]
            if not problems:
                packs[url.rsplit("/", 1)[-1]] = {"id": locale, "variant": variant["id"], "version": variant["version"],
                                                  "archive_size": size, "sha256": variant["sha256"]}
    if not packs and not errors:
        errors.append("manifest : catalogue vide")
    return packs, errors


def check_zip(pack, path):
    """Replay install(): exact size, SHA-256, extractVerified and validateInstalled. Return the errors."""
    errors = []
    if path.stat().st_size != pack["archive_size"]:
        errors.append(f"taille {path.stat().st_size} au lieu de archive_size {pack['archive_size']}")
    if file_hash(path, "sha256").upper() != pack["sha256"].upper():
        errors.append("SHA-256 différent du manifest")
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        errors += [f"chemin refusé par le client : {i.filename!r}" for i in infos if unsafe(i.filename)]
        files = [i.filename.replace("\\", "/") for i in infos if not i.is_dir()]
        if len(files) != len(set(files)):
            errors.append("entrée en double (Files.newOutputStream CREATE_NEW échouerait)")
        if sum(i.file_size for i in infos) > MAX_EXTRACTED:
            errors.append("plus de 12 Gio une fois décompressé")
        errors += [f"fichier manquant : {name}" for name in REQUIRED_FILES if name not in files]
        if "model/graph/HCLG.fst" not in files and not {"model/graph/HCLr.fst", "model/graph/Gr.fst"} <= set(files):
            errors.append("graphe Vosk incomplet (HCLG.fst ou HCLr.fst + Gr.fst)")
        if errors:
            return errors
        try:
            descriptor = json.loads(archive.read("pack.json"))
            dictionary = json.loads(archive.read("dictionary.json"))
        except ValueError as error:
            return [f"JSON illisible : {error}"]
    expected = {"id": pack["id"], "version": pack["version"], "variant": pack["variant"], "engine": "vosk"}
    actual = {key: descriptor.get(key) for key in expected}
    if actual != expected:
        errors.append(f"pack.json {actual} au lieu de {expected}")
    if dictionary.get("language") != pack["id"] or not isinstance(dictionary.get("aliases"), list):
        errors.append("dictionary.json : language différent de l'id ou aliases absent")
    return errors


def load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {"schema_version": 2, "languages": []}


def save_manifest(manifest):
    manifest["languages"].sort(key=lambda language: language["id"])
    for language in manifest["languages"]:
        language["variants"].sort(key=lambda variant: (variant["id"] != "small", variant["id"]))
    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cmd_add(args):
    """Build the pack of one Vosk language/variant, then upsert its manifest entry if every check passes."""
    release = re.fullmatch(r"v(\d+\.\d+\.\d+)", args.release)
    if not release:
        sys.exit(f"--release {args.release} : format vX.Y.Z attendu.")
    version = release.group(1)
    with fetch(MODEL_LIST_URL) as response:
        model = pick_model(json.load(response), args.lang, args.variant, args.model)
    locale, english, native = LANGUAGES.get(args.lang, (None, model["lang_text"], model["lang_text"]))
    locale = args.locale or locale
    if not locale or not LOCALE_RE.fullmatch(locale):
        sys.exit(f"Locale Minecraft inconnue pour {args.lang} : passe --locale xx_yy.")
    license_name = model_license(model["name"])
    if license_name != "Apache 2.0":
        sys.exit(f"{model['name']} : licence « {license_name} » et non Apache 2.0 ({MODELS_PAGE_URL}), pack refusé.")
    print(f"{locale}/{args.variant} {version} <- {model['name']} ({license_name})")
    path = build_pack(download(model), model, locale, args.variant, version, DIST)
    description, hardware = TEXTS[("fr" if locale.startswith("fr_") else "en", args.variant)]
    entry = {
        "id": args.variant,
        "name": args.variant.capitalize(),
        "version": version,
        "download_url": f"https://github.com/{REPO}/releases/download/{args.release}/{path.name}",
        "archive_size": path.stat().st_size,
        "sha256": file_hash(path, "sha256").upper(),
        "description": description,
        "hardware": hardware,
        "recommended": args.variant == "small",
        "model": model["name"],
        "license": "Apache-2.0",
    }
    manifest = load_manifest()
    language = next((item for item in manifest["languages"] if item["id"] == locale), None)
    if language is None:
        language = {"id": locale, "language": english, "native_name": native, "variants": []}
        manifest["languages"].append(language)
    old = next((item for item in language["variants"] if item["id"] == args.variant), None)
    if old and old["download_url"] == entry["download_url"] and old["sha256"] != entry["sha256"]:
        print(f"ATTENTION : {path.name} change de contenu à la même adresse. Si {args.release} est déjà publié, "
              "change de --release.")
    language["variants"] = [item for item in language["variants"] if item["id"] != args.variant] + [entry]
    packs, errors = check_manifest(manifest)
    errors += check_zip(packs[path.name], path) if path.name in packs else []
    if errors:
        sys.exit("manifest.json non modifié :\n  " + "\n  ".join(errors))
    save_manifest(manifest)
    print(json.dumps(entry, indent=2, ensure_ascii=False))


def cmd_check(_args):
    """Check manifest.json, then every zip of dist/ that it references; exit 1 on any error."""
    packs, errors = check_manifest(load_manifest())
    for name, pack in packs.items():
        path = DIST / name
        if not path.exists():
            print(f"{name} : absent de dist/, non vérifié (déjà publié ?)")
            continue
        problems = check_zip(pack, path)
        print(f"{name} : " + ("OK" if not problems else "ERREUR"))
        errors += [f"{name} : {problem}" for problem in problems]
    for path in sorted(DIST.glob("*.zip")):
        if path.name not in packs:
            print(f"{path.name} : présent dans dist/ mais absent du manifest")
    for error in errors:
        print(f"  {error}")
    print(f"{len(packs)} pack(s) dans le manifest, {len(errors)} erreur(s).")
    sys.exit(1 if errors else 0)


def cmd_self_test(_args):
    """Offline checks of model picking, path rules, deterministic packing and the client checks."""
    assert all(map(unsafe, ["", " ", "/x", "../x", "a/../b", "C:/x", "a\\..\\b"])) and not unsafe("model/am/final.mdl")
    models = [{"lang": "fr", "type": "small", "obsolete": "false", "size": 1, "version": "0.22", "name": "new"},
              {"lang": "fr", "type": "small", "obsolete": "false", "size": 1, "version": "0.3", "name": "old"},
              {"lang": "fr", "type": "small", "obsolete": "true", "size": 1, "version": "0.99", "name": "obsolete"},
              {"lang": "fr", "type": "big", "obsolete": "false", "size": MAX_ARCHIVE, "version": "1", "name": "huge"}]
    assert pick_model(models, "fr", "small")["name"] == "new"
    assert pick_model(models, "fr", "small", "obsolete")["name"] == "obsolete"
    try:
        pick_model(models, "fr", "normal")
        raise AssertionError("a model over 2 GiB must not be picked")
    except SystemExit:
        pass
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        vosk = tmp / "vosk-model-test.zip"
        with zipfile.ZipFile(vosk, "w") as archive:
            for name in REQUIRED_FILES[2:] + ("model/graph/HCLG.fst",):
                archive.writestr("vosk-model-test/" + name[len("model/"):], b"data")
        model = {"name": "vosk-model-test", "url": "https://example.invalid/vosk-model-test.zip"}
        path = build_pack(vosk, model, "fr_fr", "small", "1.0.0", tmp)
        sha256 = file_hash(path, "sha256")
        assert file_hash(build_pack(vosk, model, "fr_fr", "small", "1.0.0", tmp), "sha256") == sha256
        variant = {"id": "small", "version": "1.0.0", "archive_size": path.stat().st_size, "sha256": sha256,
                   "download_url": f"https://example.invalid/{path.name}"}
        manifest = {"schema_version": 2, "languages": [
            {"id": "fr_fr", "language": "French", "native_name": "Français", "variants": [variant]}]}
        packs, errors = check_manifest(manifest)
        assert not errors and check_zip(packs[path.name], path) == [], (errors, check_zip(packs[path.name], path))
        assert check_zip(dict(packs[path.name], version="2.0.0"), path)
        variant["download_url"] = variant["download_url"].replace("https", "http")
        assert check_manifest(manifest)[1]
    print("self-test OK")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="construit un pack depuis un modèle Vosk et met à jour manifest.json")
    add.add_argument("lang", help="code langue Vosk : fr, en-us, de, es, cn, ua…")
    add.add_argument("--variant", choices=VOSK_TYPES, required=True)
    add.add_argument("--locale", help="locale Minecraft (fr_fr, en_us…) si la table intégrée ne convient pas")
    add.add_argument("--model", help="nom exact du modèle Vosk au lieu du plus récent")
    add.add_argument("--release", default=RELEASE, help=f"tag de release GitHub (défaut {RELEASE})")
    add.set_defaults(run=cmd_add)
    commands.add_parser("check", help="rejoue les contrôles du mod sur manifest.json et dist/*.zip").set_defaults(
        run=cmd_check)
    commands.add_parser("self-test", help="tests hors ligne de l'outil").set_defaults(run=cmd_self_test)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
