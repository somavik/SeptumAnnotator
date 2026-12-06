import csv
import datetime
import os
import tempfile
from dataclasses import dataclass

from SeptumAnnotatorLib.labels import loadLabelConfig


TABLE_COLUMNS = (
    "case_id",
    "ct_path",
    "seg_path",
    "label_config",
    "skeleton_lv_aorta",
    "skeleton_rv_pa",
)
PATH_COLUMNS = TABLE_COLUMNS[1:]
PLANE_FIELDS = (
    "mode",
    "upper",
    "lower",
    "gt_index",
    "tilt_override",
    "tilt_a",
    "tilt_b",
    "point_ras",
    "normal_ras",
)
PLANE_COLUMNS = tuple(
    f"{outflow}_{field}"
    for outflow in ("lvAorta", "rvPa")
    for field in PLANE_FIELDS
)
MANIFEST_COLUMNS = (
    "case_id",
    "status",
    "seconds",
    "updated_at",
    "seed_strategy",
    "region",
    "d_mm",
) + PLANE_COLUMNS
STATUSES = ("todo", "in_progress", "done")


def caseIdFromPath(path: str) -> str:
    """A fájlnév kiterjesztés nélkül, pl. ct_1001_fixed_image.nii.gz -> ct_1001_fixed_image."""
    return os.path.basename(path).split(".")[0]


@dataclass
class CaseSpec:
    """Egy eset összes bemenete. Csak adat: a fájlokat nem olvassa, nem ellenőrzi."""

    ct_path: str
    seg_path: str
    label_config_path: str
    skeleton_lv_aorta_path: str = ""
    skeleton_rv_pa_path: str = ""
    generate_skeletons: bool = False
    case_id: str = ""

    def __post_init__(self):
        if not self.case_id.strip():
            self.case_id = caseIdFromPath(self.ct_path)
        if self.generate_skeletons:
            self.skeleton_lv_aorta_path = self.skeleton_rv_pa_path = ""


def _readRows(path: str):
    """CSV -> (fejléc, sorok listája szótárként). Vessző és pontosvessző is jó."""
    name = os.path.basename(path)
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not UTF-8. In Excel: Save As -> 'CSV UTF-8'.") from None
    if not lines:
        return [], []
    try:
        dialect = csv.Sniffer().sniff(lines[0], delimiters=",;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(lines, dialect)
    header = [column.strip().lower() for column in next(reader)]
    rows = [dict(zip(header, (value.strip() for value in values))) for values in reader]
    return header, rows


def _resolve(value: str, base_dir: str) -> str:
    """Relatív útvonal -> abszolút, a táblázat mappájához képest."""
    if not value:
        return ""
    return os.path.normpath(value if os.path.isabs(value) else os.path.join(base_dir, value))


def readCaseTable(path: str) -> list[CaseSpec]:
    """A Grind-táblázat sorai CaseSpec-ekként, a táblázat sorrendjében."""
    name = os.path.basename(path)
    base_dir = os.path.dirname(os.path.abspath(path))
    header, rows = _readRows(path)
    missing = [column for column in TABLE_COLUMNS if column not in header]
    if missing:
        raise ValueError(f"{name}: missing columns {missing}")
    duplicates = sorted({column for column in header if header.count(column) > 1})
    if duplicates:
        raise ValueError(f"{name}: duplicate columns {duplicates}")

    specs = []
    empty_ids = []
    for line_no, row in enumerate(rows, start=2):
        if not any(row.values()):
            continue
        case_id = row.get("case_id", "")
        if not case_id:
            empty_ids.append(line_no)
            continue

        paths = {column: _resolve(row.get(column, ""), base_dir) for column in PATH_COLUMNS}
        specs.append(CaseSpec(
            ct_path=paths["ct_path"],
            seg_path=paths["seg_path"],
            label_config_path=paths["label_config"],
            skeleton_lv_aorta_path=paths["skeleton_lv_aorta"],
            skeleton_rv_pa_path=paths["skeleton_rv_pa"],
            case_id=case_id,
        ))

    if empty_ids:
        raise ValueError(f"{name}: empty case_id in line(s) {empty_ids}")
    return specs


def validateCases(specs: list[CaseSpec]) -> list[str]:
    """Az összes probléma listája; üres lista = minden rendben."""
    problems, seen = [], set()
    for spec in specs:
        if spec.case_id in seen:
            problems.append(f"{spec.case_id}: duplicate case_id")
        seen.add(spec.case_id)
        for column, path in (
            ("ct_path", spec.ct_path),
            ("seg_path", spec.seg_path),
            ("label_config", spec.label_config_path),
            ("skeleton_lv_aorta", spec.skeleton_lv_aorta_path),
            ("skeleton_rv_pa", spec.skeleton_rv_pa_path),
        ):
            if not path or not os.path.isfile(path):
                problems.append(f"{spec.case_id}: {column} not found: {path or '(empty)'}")
    for config in sorted({
        spec.label_config_path
        for spec in specs
        if os.path.isfile(spec.label_config_path)
    }):
        try:
            loadLabelConfig(config)
        except ValueError as exc:
            problems.append(str(exc))
    return problems


class Manifest:
    """manifest.csv a kimeneti mappában: esetenként állapot, idő és a seed-beállítás."""

    def __init__(self, path: str, case_ids):
        self.path = path
        self.rows = {}
        if os.path.isfile(path):
            _, rows = _readRows(path)
            for row in rows:
                if row.get("case_id"):
                    self.rows[row["case_id"]] = {
                        column: row.get(column.lower(), "") for column in MANIFEST_COLUMNS
                    }
        for case_id in case_ids:
            if case_id not in self.rows:
                self.rows[case_id] = {
                    **dict.fromkeys(MANIFEST_COLUMNS, ""),
                    "case_id": case_id,
                    "status": "todo",
                }
        self.save()

    def status(self, case_id: str) -> str:
        return self.rows[case_id]["status"]

    def update(self, case_id: str, status: str, **fields) -> None:
        """Állapot és opcionális mezők (seconds, seed_strategy, region, d_mm) mentése."""
        if status not in STATUSES:
            raise ValueError(f"Unknown status: {status}")
        row = self.rows[case_id]
        for key, value in fields.items():
            if key in MANIFEST_COLUMNS:
                row[key] = "" if value is None else str(value)
        row["status"] = status
        row["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        self.save()

    def nextCase(self, ordered_ids):
        """A táblázat sorrendjében az első nem kész eset (a félbehagyott is), vagy None."""
        return next((case_id for case_id in ordered_ids if self.status(case_id) != "done"), None)

    def counts(self, ordered_ids) -> dict:
        result = dict.fromkeys(STATUSES, 0)
        for case_id in ordered_ids:
            result[self.status(case_id)] += 1
        return result

    def save(self) -> None:
        """Ideiglenes fájlba ír, majd egy lépésben cseréli: leállás esetén sem sérül a manifest."""
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=MANIFEST_COLUMNS, delimiter=";")
                writer.writeheader()
                writer.writerows(self.rows.values())
            os.replace(tmp, self.path)
        except PermissionError as exc:
            raise PermissionError(
                f"{self.path} is locked (open in Excel?). Close it and try again."
            ) from exc
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
