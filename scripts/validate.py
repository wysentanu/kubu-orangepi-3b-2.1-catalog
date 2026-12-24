#!/usr/bin/env python3
"""Validate every Kubu catalog app under apps/<app-id>/.

Checks performed:
  1. Safe directory naming (ASCII alphanumeric, '-', '_', <=64 chars).
  2. Required files exist (app.yaml, compose.yaml) and no .env/secrets committed.
  3. app.yaml schema validation (name, expose, env field specs, arch, icon file).
  4. Real icon/logo file check (exists inside app dir, valid image extension, <=2 MiB).
  5. compose.yaml YAML & Compose v2 hygiene (non-empty services, image/build,
     no Runtipi leftovers, no unquoted boolean restart: no, expose.service matches).
  6. Optional `kubu validate <dir> --json` check (when --kubu is passed or found).
  7. Optional `docker compose config -q` check (when --docker is passed).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:[:?\-+][^}]*)?\}")
VALID_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
VALID_ARCHS = {"arm64", "amd64"}
VALID_ENV_TYPES = {"text", "password", "boolean", "number", "path"}
MAX_ICON_BYTES = 2 * 1024 * 1024
WELL_KNOWN_GLOBALS = {
    "APP_DATA_DIR",
    "DATA_FOLDER_HOST",
    "HOME_FOLDER_HOST",
    "TZ",
    "APP_PORT",
    "APP_DOMAIN",
    "APP_PROTOCOL",
    "APP_EXPOSED",
    "APP_HOST",
    "LOCAL_DOMAIN",
    "INTERNAL_IP",
    "NETWORK_INTERFACE",
    "ROOT_FOLDER_HOST",
}


def validate_app(
    app_dir: pathlib.Path,
    kubu_bin: str | None,
    check_docker: bool,
    strict_warnings: bool,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    app_id = app_dir.name

    if not SAFE_ID_RE.match(app_id):
        errors.append(f"invalid app directory name '{app_id}'")

    # Never commit plaintext .env or key files into a public catalog.
    for forbidden in (".env", "instance.yaml", "compose.ingress.yaml"):
        if (app_dir / forbidden).exists():
            errors.append(f"forbidden runtime file committed: {forbidden}")

    app_yaml_path = app_dir / "app.yaml"
    compose_path = app_dir / "compose.yaml"
    if not app_yaml_path.is_file():
        errors.append("missing app.yaml")
        return errors, warnings
    if not compose_path.is_file():
        errors.append("missing compose.yaml")
        return errors, warnings

    # Parse app.yaml
    try:
        manifest = yaml.safe_load(app_yaml_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"app.yaml YAML parse error: {exc}")
        return errors, warnings

    if not isinstance(manifest, dict):
        errors.append("app.yaml must be a YAML mapping")
        return errors, warnings

    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("app.yaml missing non-empty string 'name'")

    arch = manifest.get("arch")
    if arch is not None:
        if not isinstance(arch, list) or any(a not in VALID_ARCHS for a in arch):
            errors.append(f"app.yaml 'arch' must be a list of {sorted(VALID_ARCHS)}")

    icon = manifest.get("icon")
    if icon:
        if not isinstance(icon, str):
            errors.append("app.yaml 'icon' must be a string")
        elif "://" not in icon:
            icon_path = (app_dir / icon).resolve()
            if not str(icon_path).startswith(str(app_dir.resolve())):
                errors.append(f"app.yaml 'icon' escapes app directory: {icon}")
            elif not icon_path.is_file():
                errors.append(f"app.yaml 'icon' file not found: {icon}")
            elif icon_path.suffix.lower() not in VALID_IMAGE_EXTS:
                errors.append(f"unsupported icon extension: {icon_path.suffix}")
            elif icon_path.stat().st_size == 0 or icon_path.stat().st_size > MAX_ICON_BYTES:
                errors.append(f"icon file size out of range (1B..2MiB): {icon}")
    else:
        warnings.append("app.yaml has no 'icon' field")

    env_specs = manifest.get("env") or {}
    if not isinstance(env_specs, dict):
        errors.append("app.yaml 'env' must be a mapping")
        env_specs = {}
    for k, spec in env_specs.items():
        if not isinstance(spec, dict):
            errors.append(f"app.yaml env.{k} must be a mapping")
            continue
        ftype = spec.get("type")
        if ftype is not None and ftype not in VALID_ENV_TYPES:
            errors.append(f"app.yaml env.{k}.type invalid: {ftype}")
        secret = spec.get("secret")
        if secret is not None and (not isinstance(secret, int) or secret < 1):
            errors.append(f"app.yaml env.{k}.secret must be positive integer")

    # Parse compose.yaml
    compose_raw = compose_path.read_text(encoding="utf-8")
    try:
        compose = yaml.safe_load(compose_raw)
    except Exception as exc:
        errors.append(f"compose.yaml YAML parse error: {exc}")
        return errors, warnings

    if not isinstance(compose, dict):
        errors.append("compose.yaml must be a YAML mapping")
        return errors, warnings

    if "x-runtipi" in compose:
        errors.append("compose.yaml still contains top-level x-runtipi metadata")

    services = compose.get("services")
    if not isinstance(services, dict) or not services:
        errors.append("compose.yaml missing non-empty 'services' map")
        return errors, warnings

    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            errors.append(f"service '{svc_name}' must be a mapping")
            continue
        if not svc.get("image") and not svc.get("build"):
            errors.append(f"service '{svc_name}' missing 'image' (or 'build')")
        if isinstance(svc.get("restart"), bool):
            errors.append(
                f"service '{svc_name}' has unquoted boolean restart (use 'restart: \"no\"')"
            )
        if "x-runtipi" in svc:
            errors.append(f"service '{svc_name}' still contains x-runtipi metadata")
        labels = svc.get("labels")
        if isinstance(labels, dict) and any(str(lk).startswith("runtipi.") for lk in labels):
            errors.append(f"service '{svc_name}' still contains runtipi.* label")
        elif isinstance(labels, list) and any(str(lv).startswith("runtipi.") for lv in labels):
            errors.append(f"service '{svc_name}' still contains runtipi.* label")

    expose = manifest.get("expose")
    if expose is not None:
        if not isinstance(expose, dict):
            errors.append("app.yaml 'expose' must be a mapping")
        else:
            exp_svc = expose.get("service")
            exp_port = expose.get("port")
            if not isinstance(exp_svc, str) or exp_svc not in services:
                errors.append(
                    f"app.yaml expose.service '{exp_svc}' not found in compose.yaml services"
                )
            if not isinstance(exp_port, int) or not (1 <= exp_port <= 65535):
                errors.append(f"app.yaml expose.port invalid: {exp_port}")

    # Check undefined variables
    declared = set(env_specs.keys()) | WELL_KNOWN_GLOBALS
    refs = set(VAR_REF_RE.findall(compose_raw))
    missing_vars = sorted(refs - declared)
    if missing_vars:
        warnings.append(f"undeclared compose vars: {', '.join(missing_vars)}")

    # Optional `kubu validate` check
    if kubu_bin:
        res = subprocess.run(
            [kubu_bin, "validate", str(app_dir), "--json"],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            try:
                rep = json.loads(res.stdout)
                for e in rep.get("errors", []):
                    errors.append(f"kubu validate: {e}")
            except Exception:
                errors.append(
                    f"kubu validate failed: {(res.stderr or res.stdout).strip()[:200]}"
                )

    # Optional `docker compose config -q` check with synthetic env
    if check_docker:
        env_lines = [
            f"APP_DATA_DIR=/tmp/kubu-validate/{app_id}",
            "DATA_FOLDER_HOST=/mnt/data",
            "HOME_FOLDER_HOST=/home/kubu",
            "ROOT_FOLDER_HOST=/tmp/kubu-root",
            "TZ=UTC",
            "APP_PORT=8080",
            "APP_DOMAIN=example.local",
            "APP_PROTOCOL=https",
            "APP_HOST=example.local",
            "LOCAL_DOMAIN=local",
            "INTERNAL_IP=127.0.0.1",
            "NETWORK_INTERFACE=127.0.0.1",
        ]
        for var in sorted(set(env_specs.keys()) | refs):
            if var in WELL_KNOWN_GLOBALS:
                continue
            spec = env_specs.get(var, {})
            default = spec.get("default")
            if default not in (None, ""):
                val = str(default)
            elif spec.get("type") == "number":
                val = "1"
            elif spec.get("type") == "boolean":
                val = "false"
            elif spec.get("type") == "path" or var.endswith(("_DIR", "_PATH", "_FOLDER", "_LOCATION")):
                val = f"/tmp/kubu-validate/{app_id}/{var.lower()}"
            else:
                val = "placeholder_value_1234"
            env_lines.append(f"{var}={val}")
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as tf:
            tf.write("\n".join(env_lines) + "\n")
            env_file = tf.name
        try:
            res = subprocess.run(
                [
                    "docker",
                    "compose",
                    "--env-file",
                    env_file,
                    "-f",
                    str(compose_path),
                    "config",
                    "-q",
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                errors.append(
                    f"docker compose config: {res.stderr.strip().splitlines()[-1] if res.stderr.strip() else 'failed'}"
                )
        finally:
            os.unlink(env_file)

    if strict_warnings and warnings:
        errors.extend(f"warning(strict): {w}" for w in warnings)

    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a Kubu app catalog repository.")
    parser.add_argument(
        "root",
        nargs="?",
        default=str(pathlib.Path(__file__).resolve().parent.parent),
        help="Path to the catalog repository root (default: parent of scripts/)",
    )
    parser.add_argument("--kubu", default=None, help="Path to kubu binary for `kubu validate`")
    parser.add_argument(
        "--docker",
        action="store_true",
        help="Also validate every compose.yaml using `docker compose config -q`",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as errors",
    )
    args = parser.parse_args()

    root = pathlib.Path(args.root).resolve()
    apps_dir = root / "apps"
    if not apps_dir.is_dir():
        print(f"ERROR: no apps/ directory found at {apps_dir}", file=sys.stderr)
        return 1

    kubu_bin = args.kubu or shutil.which("kubu")
    if not kubu_bin:
        for candidate in (
            root.parent / "kubu/target/release/kubu",
            root.parent / "kubu/target/debug/kubu",
        ):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                kubu_bin = str(candidate)
                break

    app_dirs = sorted(p for p in apps_dir.iterdir() if p.is_dir())
    if not app_dirs:
        print(f"ERROR: no app directories found under {apps_dir}", file=sys.stderr)
        return 1

    print(
        f"Validating {len(app_dirs)} apps in {root.name} "
        f"(kubu={'yes' if kubu_bin else 'no'}, docker={'yes' if args.docker else 'no'})..."
    )

    failed = 0
    warned = 0
    for app_dir in app_dirs:
        errs, warns = validate_app(app_dir, kubu_bin, args.docker, args.strict)
        if errs:
            failed += 1
            print(f"  FAIL  {app_dir.name}:")
            for e in errs:
                print(f"        - {e}")
        elif warns:
            warned += 1

    passed = len(app_dirs) - failed
    print(f"\nSummary: {passed}/{len(app_dirs)} passed, {failed} failed, {warned} with warnings.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
