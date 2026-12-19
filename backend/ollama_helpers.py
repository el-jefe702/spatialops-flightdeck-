"""Local Ollama generation, callsign nicknaming & entity quote estimation."""
from __future__ import annotations
import json, os, re, urllib.request
from typing import Any, Dict, Tuple

def _ollama_generate(prompt: str, json_mode: bool = False, num_predict: int = 400, timeout: int = 22) -> Tuple[str, str]:
    base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
    base_url = base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env
    preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
    model_to_use = preferred
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=2.5) as tr:
            names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
            if names and preferred not in names:
                instruct = [n for n in names if "instruct" in n.lower()]
                model_to_use = instruct[0] if instruct else names[0]
    except Exception as _exc:
        print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
    payload: Dict[str, Any] = {
        "model": model_to_use,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.25, "num_predict": num_predict},
    }
    if json_mode:
        payload["format"] = "json"
    try:
        req = urllib.request.Request(
            f"{base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
            raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
            if raw:
                return raw, "ollama"
    except Exception as _exc:
        print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)
    return "", "fallback"

def _generate_nickname(content: str) -> tuple[str, str]:
    import re
    base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
    if base_env.endswith("/api/generate"):
        base_url = base_env[: -len("/api/generate")]
    else:
        base_url = base_env
    gen_url = f"{base_url}/api/generate"
    preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()

    model_to_use = preferred
    try:
        tags_req = urllib.request.Request(f"{base_url}/api/tags", method="GET")
        with urllib.request.urlopen(tags_req, timeout=2.5) as tr:
            tdata = json.loads(tr.read().decode("utf-8"))
            names = [m.get("name", "") for m in (tdata.get("models") or []) if m.get("name")]
            if names and preferred not in names:
                instruct = [n for n in names if "instruct" in n.lower()]
                model_to_use = instruct[0] if instruct else names[0]
    except Exception as _exc:
        print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)

    banned = {"argon", "gemini", "claude", "cascade", "jetski", "antigravity", "omni", "nexus", "synergy", "aether"}
    nickname = ""
    source = "ollama"
    if content:
        try:
            prompt = (
                "Write a short 2 or 3 word tactical engineering project title separated by spaces "
                "(for example: P4 Telemetry Enclosure, Zero Drift Fixture, Fiber Rack Cutover). "
                "Reply with ONLY the 2 or 3 words separated by spaces, no punctuation:\n\n"
                + content[:1000]
            )
            req = urllib.request.Request(
                gen_url,
                data=json.dumps(
                    {
                        "model": model_to_use,
                        "prompt": prompt,
                        "stream": False,
                        "options": {"temperature": 0.3, "num_predict": 20},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw = str(data.get("response") or "")
                raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
                raw = raw.strip("\"'`*_.:;- \n\t").splitlines()[0] if raw else ""
                words = [w for w in re.split(r"\s+", raw) if w and w.lower().strip(".,") not in banned][:4]
                nickname = " ".join(words)[:44].strip()
        except Exception:
            source = "fallback"

    if not nickname:
        stop = {"the", "and", "for", "with", "that", "this", "from", "into", "build", "need", "want"}
        words = [
            w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", content)
            if w.lower() not in stop and w.lower() not in banned
        ][:3]
        nickname = " ".join(w if any(c.isdigit() or c.isupper() for c in w[1:]) else w.capitalize() for w in words) or "726 Ops Build"
        source = "fallback"
    return nickname, source

def _estimate_entity_quote(entity: str, content: str) -> Dict[str, Any]:
    import re
    profiles: Dict[str, Dict[str, Any]] = {
        "SLCreations": {
            "design_rate": 75.0,
            "machine_rate": 40.0,
            "finish_rate": 50.0,
            "bom_mult": 1.40,
            "base_fee": 0.0,
            "defaults": {"design_hrs": 1.6, "machine_hrs": 0.75, "finish_hrs": 0.70, "bom_usd": 25.0},
            "hint": "physical studio craft (laser cutting, CNC routing, 3D printing, bespoke gifts/wood/acrylic). Typical single bespoke item: design_hrs 1.0-2.5, machine_hrs 0.4-1.5, finish_hrs 0.5-1.2, bom_usd 15-50.",
        },
        "FieldIT": {
            "design_rate": 140.0,
            "machine_rate": 0.0,
            "finish_rate": 0.0,
            "bom_mult": 1.20,
            "base_fee": 95.0,
            "defaults": {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5},
            "hint": "on-site IT/network/rack field work order. design_hrs = on-site tech hours (1.0-8.0), machine_hrs = 0, finish_hrs = 0, bom_usd = cables/hardware parts (0-400).",
        },
        "Defiant Fungi": {
            "design_rate": 40.0,
            "machine_rate": 0.0,
            "finish_rate": 0.0,
            "bom_mult": 2.50,
            "base_fee": 0.0,
            "defaults": {"design_hrs": 1.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 48.0},
            "hint": "mycology cultivation kit or batch run. design_hrs = lab/prep hours (0.5-6.0), machine_hrs = 0, finish_hrs = 0, bom_usd = raw substrate/spawn/packaging COGS (15-200).",
        },
        "SpatialOps": {
            "design_rate": 150.0,
            "machine_rate": 0.0,
            "finish_rate": 0.0,
            "bom_mult": 1.15,
            "base_fee": 0.0,
            "defaults": {"design_hrs": 30.0, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 260.87},
            "hint": "systems architecture, CAD automation, XR, or software pipeline build. design_hrs = engineering hours (8-60), machine_hrs = 0, finish_hrs = 0, bom_usd = cloud/compute/hardware pass-through (50-800).",
        },
    }
    prof = profiles.get("FieldIT" if entity == "FieldIT-WhiteLabel" else entity, profiles["SpatialOps"])
    vals = dict(prof["defaults"])
    source = "preset"

    if content.strip():
        base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
        base_url = base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env
        preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
        model_to_use = preferred
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=2.5) as tr:
                names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
                if names and preferred not in names:
                    instruct = [n for n in names if "instruct" in n.lower()]
                    model_to_use = instruct[0] if instruct else names[0]
        except Exception as _exc:
            print(f"[flightdeck-api] non-fatal: {_exc}", flush=True)

        prompt = (
            f"Estimate realistic effort and raw material cost for entity '{entity}' ({prof['hint']}).\n"
            f"Project brief: {content[:800]}\n"
            "Return ONLY valid JSON with numeric keys: "
            '{"design_hrs": number, "machine_hrs": number, "finish_hrs": number, "bom_usd": number}'
        )
        try:
            req = urllib.request.Request(
                f"{base_url}/api/generate",
                data=json.dumps(
                    {
                        "model": model_to_use,
                        "prompt": prompt,
                        "stream": False,
                        "format": "json",
                        "options": {"temperature": 0.2, "num_predict": 90},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=18) as resp:
                raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
                raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
                m_json = re.search(r"\{[\s\S]*\}", raw)
                if m_json:
                    parsed = json.loads(m_json.group(0))
                    for k in ("design_hrs", "machine_hrs", "finish_hrs", "bom_usd"):
                        if isinstance(parsed.get(k), (int, float)) and parsed[k] >= 0:
                            vals[k] = round(float(parsed[k]), 2)
                    source = "ollama"
        except Exception:
            source = "preset"

    full_val = round(
        prof["base_fee"]
        + (vals["design_hrs"] * prof["design_rate"])
        + (vals["machine_hrs"] * prof["machine_rate"])
        + (vals["finish_hrs"] * prof["finish_rate"])
        + (vals["bom_usd"] * prof["bom_mult"]),
        2,
    )
    if entity == "SLCreations":
        floor_val = round((vals["bom_usd"] * prof["bom_mult"]) + (vals["machine_hrs"] * prof["machine_rate"]), 2)
    elif entity in ("FieldIT", "FieldIT-WhiteLabel"):
        floor_val = round(prof["base_fee"] + (vals["bom_usd"] * prof["bom_mult"]), 2)
    elif entity == "Defiant Fungi":
        floor_val = round(vals["bom_usd"] * 1.25, 2)
    else:
        floor_val = round(max(vals["bom_usd"] * prof["bom_mult"], full_val * 0.2958), 2)

    floor_val = max(15.0, min(floor_val, full_val))
    return {
        "entity": entity,
        "source": source,
        "inputs": vals,
        "full_value_usd": full_val,
        "partner_usd": round(full_val * 0.75, 2),
        "ff_usd": round(full_val * 0.50, 2),
        "overhead_floor_usd": floor_val,
    }

