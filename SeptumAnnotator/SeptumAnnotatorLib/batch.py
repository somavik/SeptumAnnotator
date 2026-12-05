import os
from dataclasses import dataclass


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
