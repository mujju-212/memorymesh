"""Dockerfile and docker-compose scanners. Environment values are never read."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

import yaml

from memorymesh.scan.model import MAX_QUOTE, Finding, Out, ScanCtx, ScanError, first_quote, locate


_EXCLUDED_DIRS = {"node_modules", "tests", "test", "fixtures", "docs", "doc", "examples"}
_ARG_DEFAULT_RE = re.compile(r"(?i)^ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(.+)$")
_ARG_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_dockerfile(relpath: str) -> bool:
    p = PurePosixPath(relpath.replace("\\", "/"))
    name = p.name
    named = name == "Dockerfile" or name.startswith("Dockerfile.") or name.endswith(".Dockerfile")
    if not named:
        return False
    parents_low = [part.lower() for part in p.parts[:-1]]
    if any(part in _EXCLUDED_DIRS for part in parents_low):
        return False
    if name == "Dockerfile" and len(p.parts) >= 3 and parents_low[0] == "src":
        return False
    return (
        len(p.parts) <= 3
        or any(part in ("docker", "deploy") for part in parents_low)
    )


def _substitute_args(image: str, args: dict[str, str]) -> str:
    def _repl(m: re.Match[str]) -> str:
        key = m.group(1) or m.group(3)
        fallback = m.group(2)
        if key in args:
            return args[key]
        if fallback is not None:
            return fallback
        return m.group(0)

    return _ARG_REF_RE.sub(_repl, image)


def scan_dockerfile(text: str, ctx: ScanCtx) -> list:
    subject = f"dockerfile:{ctx.relpath}"
    out: list[Finding] = []
    aliases: dict[str, str] = {}
    arg_defaults: dict[str, str] = {}
    final = None
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        m_arg = _ARG_DEFAULT_RE.match(line)
        if m_arg:
            val = m_arg.group(2).strip().strip('"').strip("'")
            if val:
                arg_defaults[m_arg.group(1)] = val
            continue
        m = re.match(r"(?i)^FROM\s+(.*)$", line)
        if m:
            toks = [t for t in m.group(1).split() if not t.startswith("--")]
            if not toks:
                continue
            raw_img = _substitute_args(toks[0], arg_defaults)
            image = aliases.get(raw_img.lower(), raw_img)
            if len(toks) >= 3 and toks[1].lower() == "as":
                aliases[toks[2].lower()] = image
            final = (image, no, line)
            continue
        m = re.match(r"(?i)^EXPOSE\s+(.*)$", line)
        if m:
            for tok in m.group(1).split():
                if tok.startswith("#"):
                    break
                if re.fullmatch(r"\d{1,5}(-\d{1,5})?(/(tcp|udp))?", tok, re.I):
                    out.append(Finding(subject, "exposes_port", tok.lower(), line[:MAX_QUOTE], no))
    if final and "$" not in final[0]:
        out.append(Finding(subject, "docker_base_image", final[0], final[2][:MAX_QUOTE], final[1]))
    return out


_COMPOSE_FILES = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}


def is_compose(relpath: str) -> bool:
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.name not in _COMPOSE_FILES or len(p.parts) > 4:
        return False
    return not any(part.lower() in _EXCLUDED_DIRS for part in p.parts[:-1])


def _service_line(text: str, service: str) -> int:
    in_services = False
    pat = re.compile(rf"^\s+{re.escape(service)}\s*:")
    for no, line in enumerate(text.splitlines(), 1):
        if re.match(r"^services\s*:", line):
            in_services = True
        elif in_services and pat.match(line):
            return no
    return 1


def scan_compose(text: str, ctx: ScanCtx) -> list:
    try:
        data = yaml.load(text, Loader=yaml.BaseLoader)  # BaseLoader: every scalar is a string
    except yaml.YAMLError as exc:
        raise ScanError(f"invalid YAML: {exc}") from exc
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict):
        return []
    out = Out()
    for svc, cfg in services.items():
        if not isinstance(cfg, dict):
            continue
        start = _service_line(text, svc)
        local = f"compose:{svc}"
        image = cfg.get("image")
        if isinstance(image, str) and image and "$" not in image:
            out.add(local, "compose_image", image,
                    first_quote(locate(text, image, start), locate(text, f"{svc}:", start)))
        ports = cfg.get("ports")
        for item in ports if isinstance(ports, list) else []:
            if isinstance(item, dict):
                target, published = item.get("target", ""), item.get("published", "")
                value = f"{published}:{target}" if published and target else str(target)
                needle = str(target)
            else:
                value = needle = str(item)
            value = value.strip()
            if not value or "$" in value:
                continue
            out.add(local, "publishes_port", value,
                    first_quote(locate(text, needle, start), locate(text, f"{svc}:", start)))
    return list(out)
