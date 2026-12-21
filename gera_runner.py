import subprocess
import os
import re
import json
import time
from pathlib import Path

from planilla_v16 import MergeDecisionNeeded, prepare_latest

# Path to store output folder info
GERA_OUTPUT_FOLDER = "C:\\Users\\cmt\\Documents\\Repsitories\\EsgCmt-API\\errors"  # Update this to match your output folder
ESG_REPOSITORY = Path(r"C:\Users\cmt\Documents\Repsitories\EsgCmt-API")
METRICS_SCRIPT = ESG_REPOSITORY / "compute_validation_metrics.py"
PROVIDERS_DIR = ESG_REPOSITORY / "CurrentData" / "providers"

# gera.py imprime "   📊 Base de datos: cmt_<cliente>_<fecha>" al armar el .env.script;
# lo leemos del stream para saber contra qué DB local calcular las métricas de validación.
DATABASE_NAME_RE = re.compile(r"Base de datos:\s*(\S+)")


def _client_dir(client_token):
    return PROVIDERS_DIR / client_token


def _load_json(path):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _compute_metrics(database_name):
    """Corre compute_validation_metrics.py contra la DB local recién poblada por gera.py."""
    result = subprocess.run(
        ["python", str(METRICS_SCRIPT), database_name],
        cwd=str(ESG_REPOSITORY),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None, (result.stderr or result.stdout or "compute_validation_metrics.py falló").strip()
    try:
        return json.loads(result.stdout.strip().splitlines()[-1]), None
    except (json.JSONDecodeError, IndexError):
        return None, "No se pudo interpretar la salida de compute_validation_metrics.py"


def _prod_empty(production):
    return not production or all(not (v or {}).get("count") for v in production.values())


def _diff_metrics(current, production):
    """{service: {metric: {actual, produccion, delta, pct}}} — solo métricas presentes en `current`.
    Sin dato de producción (falta el archivo o quedó todo en 0) produccion / delta / pct van en None,
    para no mostrar como "producción = 0" algo que no se sabe."""
    diff = {}
    unknown = _prod_empty(production)
    for service, current_values in current.items():
        prod_values = (production or {}).get(service, {})
        diff[service] = {}
        for metric, value in current_values.items():
            if unknown:
                diff[service][metric] = {"actual": value, "produccion": None, "delta": None, "pct": None}
                continue
            prod_value = prod_values.get(metric, 0) or 0
            delta = value - prod_value
            diff[service][metric] = {
                "actual": value,
                "produccion": prod_value,
                "delta": delta,
                "pct": (delta / prod_value * 100) if prod_value else None,
            }
    return diff


def refresh_production_metrics(client_token):
    """Lee las métricas de la base productiva real del cliente (compute_validation_metrics.py --prod,
    solo lectura) y actualiza production_metrics.json. Devuelve (métricas | None, error | None)."""
    try:
        result = subprocess.run(["python", str(METRICS_SCRIPT), "--prod", client_token], cwd=str(ESG_REPOSITORY),
                                capture_output=True, text=True, timeout=180)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        return (out.get("metrics") if out.get("saved") else None), (None if out.get("saved") else "producción dio todo 0")
    except Exception as e:
        return None, str(e) or "no se pudo leer producción"


def stored_comparison(client_token):
    """La última comparación del cliente (validation_metrics.json) contra production_metrics.json
    actual, para mostrarla al elegir el cliente sin volver a validar."""
    client_dir = _client_dir(client_token)
    saved = _load_json(client_dir / "validation_metrics.json")
    if not saved:
        return None
    current = {svc: {m: (v or {}).get("actual") for m, v in metrics.items()} for svc, metrics in saved.items()}
    try:
        validated_at = time.strftime("%d/%m/%Y %H:%M", time.localtime((client_dir / "validation_metrics.json").stat().st_mtime))
    except OSError:
        validated_at = None
    return {"diff": _diff_metrics(current, _load_json(client_dir / "production_metrics.json")), "validated_at": validated_at}


def run_gera(client_token=None, user=""):
    # Record the start time before running the script
    start_time = time.time()

    # every client but ICBC validates on v1.6: a v1.5 set (or an .xlsx import) is converted first
    try:
        for line in prepare_latest(client_token, PROVIDERS_DIR, ESG_REPOSITORY, user):
            yield line
    except MergeDecisionNeeded as e:
        n = (e.payload.get("analysis") or {}).get("issues", 0)
        yield (f"✋ Apollo tiene {n} factura(s) que hay que revisar antes de sumarlas a la Sheet. "
               "Decidí qué hacer con cada una y la validación sigue sola.")
        yield "__MERGE_DECISION__:" + json.dumps(e.payload, ensure_ascii=False)
        return
    except Exception as e:
        yield f"❌ No se pudo convertir la carpeta a v1.6: {e}"
        yield f"__GERA_ERROR__:{GERA_OUTPUT_FOLDER}|{start_time}|conversion v1.6"
        return

    command = ["python", "-u", "gera.py"]
    if client_token:
        command.append(client_token)

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    process = subprocess.Popen(
        command,
        cwd="C:\\Users\\cmt\\Documents\\Repsitories\\EsgCmt-API",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
        encoding="utf-8"
    )
    database_name = None
    for line in process.stdout:
        match = DATABASE_NAME_RE.search(line)
        if match:
            database_name = match.group(1)
        yield line.rstrip()
    process.stdout.close()
    return_code = process.wait()

    # Signal completion with a special marker including the start time
    if return_code == 0:
        if database_name and client_token:
            current, error = _compute_metrics(database_name)
            if current is None:
                yield f"⚠️ No se pudieron calcular las métricas de validación: {error}"
            else:
                client_dir = _client_dir(client_token)
                client_dir.mkdir(parents=True, exist_ok=True)
                # producción en vivo (lectura de la base real); si no se puede, la última foto guardada
                production, prod_error = refresh_production_metrics(client_token)
                if production is None:
                    yield f"⚠️ No se pudo leer producción ({prod_error}): se compara con la última foto guardada"
                    production = _load_json(client_dir / "production_metrics.json")
                diff = _diff_metrics(current, production)
                try:
                    (client_dir / "validation_metrics.json").write_text(
                        json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except OSError as e:
                    yield f"⚠️ No se pudo guardar validation_metrics.json: {e}"
                yield f"__GERA_METRICS__:{json.dumps(diff, ensure_ascii=False)}"
        yield f"__GERA_COMPLETED__:{GERA_OUTPUT_FOLDER}|{start_time}"
    else:
        yield f"__GERA_ERROR__:{GERA_OUTPUT_FOLDER}|{start_time}|{return_code}"
