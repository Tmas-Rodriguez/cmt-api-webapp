"""La carpeta csv_<alias>_<AAAAMMDD> de "Preparar para validación", escrita por la webapp.

Apollo (el data entry) puede correr en otra máquina que EsgCmt-API, así que no escribe en
providers/ directamente: la webapp le pide la planilla como zip (o Apollo se la manda) y la
escribe acá con las mismas reglas que tenía Apollo (libs/planilla.py, prepare_for_validation):

- cualquier otra carpeta csv_<alias>_<8 dígitos> del cliente se mueve a <cliente>/old/ (las
  exportaciones de CMT traen el .xlsx y otros archivos que no se pueden perder);
- una que escribió la app hoy (tiene el archivo marcador) se reemplaza;
- la nueva se escribe aparte y se renombra al final, así nunca aparece a medio escribir.
"""

import io
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

APP_MARKER = ".generado_por_app_carga"
_CLIENT_FOLDER = re.compile(r"[a-z0-9_]+")
_FOLDER = re.compile(r"csv_([A-Za-z0-9]+)_\d{8}")
_TABLE = re.compile(r"[a-z0-9_]+\.csv")
MAX_ZIP_BYTES = 200 * 1024 * 1024


def write_from_zip(providers_dir: Path, client_folder: str, folder: str, zip_bytes: bytes) -> dict:
    """Escribe providers/<client_folder>/<folder>/ con los CSV del zip (entradas <folder>/<tabla>.csv).
    Lanza ValueError si algo del pedido no es lo esperado."""
    m = _FOLDER.fullmatch(folder or "")
    if not _CLIENT_FOLDER.fullmatch(client_folder or "") or not m:
        raise ValueError("Carpeta inválida")
    if len(zip_bytes) > MAX_ZIP_BYTES:
        raise ValueError("El zip es demasiado grande")
    alias = m.group(1)
    files = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            parent, _, table = info.filename.partition("/")
            if parent != folder or not _TABLE.fullmatch(table):
                raise ValueError(f"Entrada inesperada en el zip: {info.filename}")
            files[table] = z.read(info)
    if not files:
        raise ValueError("El zip no trae ninguna tabla")

    client_dir = Path(providers_dir) / client_folder
    client_dir.mkdir(parents=True, exist_ok=True)
    tmp = client_dir / f".{folder}.preparando"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for table, data in files.items():
        (tmp / table).write_bytes(data)
    (tmp / APP_MARKER).write_text(
        f"Generado por la app de carga manual el {datetime.now():%d/%m/%Y %H:%M}\n", encoding="utf-8")

    pattern = re.compile(rf"csv_{re.escape(alias)}_\d{{8}}")
    moved, replaced = [], None
    for entry in sorted(p.name for p in client_dir.iterdir()):
        path = client_dir / entry
        if not (path.is_dir() and pattern.fullmatch(entry)):
            continue
        if entry == folder and (path / APP_MARKER).exists():
            shutil.rmtree(path)
            replaced = entry
            continue
        old_dir = client_dir / "old"
        old_dir.mkdir(exist_ok=True)
        target = old_dir / entry
        if target.exists():
            target = old_dir / f"{entry}_reemplazada_{datetime.now():%H%M%S}"
        shutil.move(str(path), str(target))
        moved.append(target.relative_to(client_dir).as_posix())
    tmp.rename(client_dir / folder)
    return {"folder": f"{client_folder}/{folder}", "tables": len(files),
            "moved_to_old": moved, "replaced": replaced}
