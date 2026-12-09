#!/usr/bin/env python3
"""Build Vocaboom language packs from official Vosk models and keep manifest.json in sync.

  python tools/packs.py release
  python tools/packs.py check
  python tools/packs.py self-test

The checks mirror LanguagePackManager.kt (parseCatalog, addParsedPack, install, extractVerified, validateInstalled).
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

REPO = "0ddlyoko/vocaboom-language-packs"
MODEL_LIST_URL = "https://alphacephei.com/vosk/models/model-list.json"
MODELS_PAGE_URL = "https://alphacephei.com/vosk/models"

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "manifest.json"
PACKS = ROOT / "packs.json"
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


def fetch(url, method="GET"):
    request = urllib.request.Request(url, headers={"User-Agent": "vocaboom-packs"}, method=method)
    return urllib.request.urlopen(request, timeout=60)


def published(url):
    """True when url answers 200 to a HEAD (redirects followed), False on 404; any other failure is raised."""
    try:
        with fetch(url, "HEAD") as response:
            return response.status == 200
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return False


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
    """Return the exact model name, or the newest non-obsolete model of that language and type that fits under 2 GiB.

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
    An empty catalogue is allowed: the client then shows it as offline, which is right before the first release.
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


def resolve(models, wanted):
    """Turn one packs.json entry into the pack to build: its Vosk model (pick_model rules), locale and names."""
    if not isinstance(wanted, dict) or not isinstance(wanted.get("lang"), str) or wanted.get("variant") not in VOSK_TYPES:
        sys.exit(f"packs.json : {wanted} invalide, attendu {{\"lang\": \"fr\", \"variant\": \"small\" ou \"normal\"}}.")
    model = pick_model(models, wanted["lang"], wanted["variant"], wanted.get("model"))
    locale, english, native = LANGUAGES.get(wanted["lang"], (None, model["lang_text"], model["lang_text"]))
    locale = wanted.get("locale") or locale
    if not locale or not LOCALE_RE.fullmatch(locale):
        sys.exit(f"Locale Minecraft inconnue pour {wanted['lang']} : ajoute \"locale\": \"xx_yy\" dans packs.json.")
    return {"locale": locale, "variant": wanted["variant"], "model": model, "language": english, "native_name": native}


def next_version(manifest, tags):
    """Highest X.Y.Z among the manifest versions and the vX.Y.Z tags, patch + 1; 1.0.0 when there is none.

    Tags count so that the tag of a release whose packs were all removed from the manifest is never reused.
    """
    versions = [variant["version"] for language in manifest["languages"] for variant in language["variants"]]
    versions += [tag[1:] for tag in tags if tag.startswith("v")]
    found = [tuple(map(int, version.split("."))) for version in versions if re.fullmatch(r"\d+\.\d+\.\d+", version)]
    if not found:
        return "1.0.0"
    major, minor, patch = max(found)
    return f"{major}.{minor}.{patch + 1}"


def prune_and_pick(manifest, packs, is_published):
    """Drop the manifest entries packs.json no longer lists, then return the packs to (re)build.

    A pack is skipped only when its entry comes from the same Vosk model and is_published(download_url),
    so a pack whose release asset vanished is rebuilt.
    """
    wanted = {(pack["locale"], pack["variant"]) for pack in packs}
    for language in manifest["languages"]:
        language["variants"] = [item for item in language["variants"] if (language["id"], item["id"]) in wanted]
    manifest["languages"] = [language for language in manifest["languages"] if language["variants"]]
    entries = {(language["id"], item["id"]): item for language in manifest["languages"] for item in language["variants"]}
    return [pack for pack in packs
            if not (entry := entries.get((pack["locale"], pack["variant"])))
            or entry.get("model") != pack["model"]["name"] or not is_published(entry["download_url"])]


def upsert(manifest, pack, entry):
    language = next((item for item in manifest["languages"] if item["id"] == pack["locale"]), None)
    if language is None:
        language = {"id": pack["locale"], "language": pack["language"], "native_name": pack["native_name"], "variants": []}
        manifest["languages"].append(language)
    language["variants"] = [item for item in language["variants"] if item["id"] != pack["variant"]] + [entry]


def with_wanted(packs, wanted):
    """packs.json content with [wanted] added, replacing any entry of the same language and variant."""
    same = [(p.get("lang"), p.get("variant")) == (wanted["lang"], wanted["variant"]) for p in packs]
    return [wanted if hit else p for p, hit in zip(packs, same)] if any(same) else packs + [wanted]


def save_packs(packs):
    PACKS.write_text("[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in packs) + "\n]\n", encoding="utf-8")


def cmd_want(args):
    """Add one pack to packs.json once Vosk is known to offer an Apache-2.0 model for it (nothing is built here)."""
    wanted = {"lang": args.lang, "variant": args.variant, **({"locale": args.locale} if args.locale else {})}
    with fetch(MODEL_LIST_URL) as response:
        pack = resolve(json.load(response), wanted)
    license_name = model_license(pack["model"]["name"])
    if license_name != "Apache 2.0":
        sys.exit(f"{pack['model']['name']} : licence « {license_name} » et non Apache 2.0 ({MODELS_PAGE_URL}), pack refusé.")
    save_packs(with_wanted(json.loads(PACKS.read_text(encoding="utf-8")), wanted))
    print(f"packs.json : {pack['locale']} {args.variant} <- {pack['model']['name']}")


def cmd_release(_args):
    """Build the packs of packs.json that are new, changed or missing online under the next tag; sync manifest.json.

    Nothing is written to manifest.json or $GITHUB_OUTPUT when a check fails (zips already built stay in dist/).
    """
    manifest = load_manifest()
    tags = subprocess.run(["git", "tag", "--list"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    version = next_version(manifest, tags)
    tag = f"v{version}"
    with fetch(MODEL_LIST_URL) as response:
        models = json.load(response)
    packs = [resolve(models, wanted) for wanted in json.loads(PACKS.read_text(encoding="utf-8"))]
    if len({(pack["locale"], pack["variant"]) for pack in packs}) != len(packs):
        sys.exit("packs.json : une même locale et variante apparaît deux fois.")
    for pack in packs:
        license_name = model_license(pack["model"]["name"])
        if license_name != "Apache 2.0":
            sys.exit(f"{pack['model']['name']} : licence « {license_name} » et non Apache 2.0 ({MODELS_PAGE_URL}), "
                     "pack refusé.")
    built = []
    for pack in prune_and_pick(manifest, packs, published):
        model, locale, variant = pack["model"], pack["locale"], pack["variant"]
        print(f"{locale}/{variant} {version} <- {model['name']}")
        path = build_pack(download(model), model, locale, variant, version, DIST)
        description, hardware = TEXTS[("fr" if locale.startswith("fr_") else "en", variant)]
        upsert(manifest, pack, {
            "id": variant,
            "name": variant.capitalize(),
            "version": version,
            "download_url": f"https://github.com/{REPO}/releases/download/{tag}/{path.name}",
            "archive_size": path.stat().st_size,
            "sha256": file_hash(path, "sha256").upper(),
            "description": description,
            "hardware": hardware,
            "recommended": variant == "small",
            "model": model["name"],
            "license": "Apache-2.0",
        })
        built.append(path)
    errors = check_all(manifest)
    if errors:
        sys.exit("manifest.json non modifié.")
    save_manifest(manifest)
    print(f"Tag : {tag}")
    print("\n".join(f"Construit : {path}" for path in built) or "Aucun pack à construire.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"tag={tag}\nbuilt={'true' if built else 'false'}\n")


def check_all(manifest):
    """Check the manifest, then every zip of dist/ that it references; print and return the errors."""
    packs, errors = check_manifest(manifest)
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
    return errors


def cmd_check(_args):
    sys.exit(1 if check_all(load_manifest()) else 0)


def cmd_self_test(_args):
    """Offline checks of model picking, path rules, deterministic packing, the client checks and the release plan."""
    assert with_wanted([{"lang": "fr", "variant": "small"}], {"lang": "de", "variant": "small"})[-1]["lang"] == "de"
    assert with_wanted([{"lang": "fr", "variant": "small", "model": "x"}, {"lang": "de", "variant": "small"}],
                       {"lang": "fr", "variant": "small"}) == [{"lang": "fr", "variant": "small"}, {"lang": "de", "variant": "small"}]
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
    assert check_manifest({"schema_version": 2, "languages": []}) == ({}, [])
    assert next_version({"languages": []}, []) == "1.0.0"
    manifest = {"languages": [
        {"id": "fr_fr", "variants": [{"id": "small", "version": "1.0.9", "model": "fr", "download_url": "online"},
                                     {"id": "normal", "version": "1.0.9", "model": "fr-big", "download_url": "online"}]},
        {"id": "en_us", "variants": [{"id": "small", "version": "1.0.9", "model": "en-old", "download_url": "online"}]},
        {"id": "es_es", "variants": [{"id": "small", "version": "1.0.10", "model": "es", "download_url": "gone"}]},
        {"id": "de_de", "variants": [{"id": "small", "version": "1.0.2", "model": "de", "download_url": "online"}]}]}
    assert next_version(manifest, ["v1.0.3", "latest", "vbeta"]) == "1.0.11"
    assert next_version(manifest, ["v1.0.12"]) == "1.0.13"
    packs = [{"locale": "fr_fr", "variant": "small", "model": {"name": "fr"}},
             {"locale": "en_us", "variant": "small", "model": {"name": "en-new"}},
             {"locale": "es_es", "variant": "small", "model": {"name": "es"}},
             {"locale": "it_it", "variant": "small", "model": {"name": "it"}}]
    to_build = prune_and_pick(manifest, packs, lambda url: url == "online")
    assert [pack["locale"] for pack in to_build] == ["en_us", "es_es", "it_it"], to_build
    assert [(language["id"], [item["id"] for item in language["variants"]]) for language in manifest["languages"]] == [
        ("fr_fr", ["small"]), ("en_us", ["small"]), ("es_es", ["small"])], manifest
    upsert(manifest, dict(packs[3], language="Italian", native_name="Italiano"), {"id": "small"})
    upsert(manifest, packs[1], {"id": "small", "model": "en-new"})
    assert [item["model"] for item in manifest["languages"][1]["variants"]] == ["en-new"]
    assert manifest["languages"][-1] == {"id": "it_it", "language": "Italian", "native_name": "Italiano",
                                         "variants": [{"id": "small"}]}
    print("self-test OK")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("release", help="construit les packs de packs.json nouveaux ou changés sous le tag suivant "
                                        "et met à jour manifest.json").set_defaults(run=cmd_release)
    want = commands.add_parser("want", help="ajoute une langue à packs.json après avoir vérifié son modèle Vosk")
    want.add_argument("lang", help="code langue Vosk : fr, en-us, de, es, cn, ua…")
    want.add_argument("--variant", choices=VOSK_TYPES, default="small")
    want.add_argument("--locale", help="locale Minecraft (xx_yy) si la table intégrée ne connaît pas la langue")
    want.set_defaults(run=cmd_want)
    commands.add_parser("check", help="rejoue les contrôles du mod sur manifest.json et dist/*.zip").set_defaults(
        run=cmd_check)
    commands.add_parser("self-test", help="tests hors ligne de l'outil").set_defaults(run=cmd_self_test)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
