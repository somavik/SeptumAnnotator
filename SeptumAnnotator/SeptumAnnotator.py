import os
import importlib
import sys
import time
import ctk
import qt
from typing import Optional

# Fejlesztés: a modul újratöltésekor a Lib-et is töltsük újra (függőségi sorrendben).
# -> Ha a Lib-ben változtatok, akkor elég a modult újratölteni, nem kell a Slicert újraindítani, hogy a változások érvényesüljenek.
for _name in ("batch", "geometry", "labels", "skeleton", "outflow", "seed", "case", "scene"):
    _module = sys.modules.get(f"SeptumAnnotatorLib.{_name}")
    if _module is not None:
        importlib.reload(_module)

from SeptumAnnotatorLib.geometry import Plane
from SeptumAnnotatorLib.outflow import OutflowPlane, OUTFLOWS
from SeptumAnnotatorLib.labels import REQUIRED_STRUCTURES
from SeptumAnnotatorLib.seed import SeedSettings, cutBelowPlanes
from SeptumAnnotatorLib.batch import CaseSpec, Manifest, _readRows, readCaseTable, validateCases
from SeptumAnnotatorLib.case import CaseData
from SeptumAnnotatorLib.scene import PlaneNodes, SeptumData

import slicer
from slicer.i18n import tr as _
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin


# Slicer újraindítás: slicer.util.reloadScriptedModule("SeptumAnnotator")

#
# SeptumAnnotator
#

class SeptumAnnotator(ScriptedLoadableModule):
    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("Septum Annotator") 
        self.parent.categories = ["Segmentation"] # ez alatt fog megjelenni a modul a Slicerben
        self.parent.dependencies =  ["Segmentations", "Markups"] # segmentations -> septum, struktúrák. Markups -> vágósíkok, skeleton pontok. 
        self.parent.contributors = ["Soma Szolár (BME MIT)"]  

        # _() function marks text as translatable to other languages
        self.parent.helpText = _("""
        Semi-automatic annotation of the interventricular septum: automatic seed,
        skeleton-constrained outflow planes, correction and hole QA. 
        See README.md.
        """)

        self.parent.acknowledgementText = _("""
        BME MIT
        """)

#
# SeptumAnnotatorWidget
#

# A combo boxban kiválasztott érték határozza meg, melyik panelcsoport látható.
PLANE_WIDGETS = {
    "skeleton": {"IndexWidget", "TiltWidget"},
    "free hand": {"FreeHandWidget"},
    "no connection": set(),
}
# Ezekből állnak össze a konkrét UI-nevek.
ALL_WIDGETS = ("IndexWidget", "TiltWidget", "FreeHandWidget") # Konkrét widgetek, amik a fenti dict-ben szerepelnek.
REVIEW_STRUCTURES = ("lv", "rv", "la", "ra", "aorta", "pa")
STAGE_STRUCTURES = {"lvAorta": ("lv", "aorta"), "rvPa": ("rv", "pa")}
STRUCTURE_ORDER = ("lv", "rv", "la", "ra", "aorta", "pa", "myo")

class SeptumAnnotatorWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    logic: "SeptumAnnotatorLogic"
    
    def __init__(self, parent=None):
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)
        self.logic = None
        self._currentExported = False
        self._grindActive = False
        self._manifest = None
        self._grindCurrent: Optional[CaseSpec] = None
        self._caseStart = None
        self._lastExportSeconds = None
        self._shownStage = None
        self._structures3D = set()
        self._structure3DBoxes = {}
        
        # Tárolja, hogy az adott kiáramlási síknál éppen melyik határ keresése folyik
        self._searching = {o: None for o in OUTFLOWS} # pl.: "lvAorta": None | "upper" | "lower"
        # Így a program tudja, hogy melyik csúszka mozgatása mikor frissítse az előnézetet.
        
    def _setDefaultValues(self):
        """
        Beállítja a felület alapértelmezett teszt-útvonalait és állapotait
        a gyorsabb tesztelés érdekében.
        """
        self.ui.ctPathLineEdit.currentPath = (
            r"C:\Users\somas\Desktop\25262\Onlab\project_soveny\ImageCHD_dataset\fixed_headers\ct_1001\ct_1001_fixed_image.nii.gz"
        )
        self.ui.segmentationPathLineEdit.currentPath = (
            r"C:\Users\somas\Desktop\25262\Onlab\project_soveny\ImageCHD_dataset\fixed_headers\ct_1001\ct_1001_fixed_label.nii.gz"
        )
        self.ui.labelConfigPathLineEdit.currentPath = r"C:\Users\somas\Desktop\a.json"
        self.ui.lvAortaSkeletonPathLineEdit.currentPath = (
            r"C:\Users\somas\Desktop\26271\szakgyak\generate_frame\frames\1_skeleton_lv_aorta.npz"
        )
        self.ui.rvPaSkeletonPathLineEdit.currentPath = (
            r"C:\Users\somas\Desktop\26271\szakgyak\generate_frame\frames\1_skeleton_rv_pa.npz"
        )
        self.ui.caseIdLineEdit.text = "1"

    def setup(self):
        print("[DEBUG] Setting up the SeptumAnnotatorWidget...")
        
        # Betöltjük a Qt Designerben megtervezett .ui fájlt
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SeptumAnnotator.ui"))
        self.layout.addWidget(uiWidget)
        
        # A .ui fájlban névvel rendelkező widgeteket automatikusan attribútumként tölti fel.
        self.ui = slicer.util.childWidgetVariables(uiWidget)
        self.ui.outputDirPathLineEdit.filters = ctk.ctkPathLineEdit.Dirs | ctk.ctkPathLineEdit.Writable
        self.ui.outputDirPathLineEdit.settingKey = "SeptumAnnotator/outputDir"
        self.ui.configTablePathLineEdit.filters = ctk.ctkPathLineEdit.Files | ctk.ctkPathLineEdit.Readable
        self.ui.configTablePathLineEdit.nameFilters = ["Case tables (*.csv)"]
        self._grindSpecs = []
        self._grindProblems = []

        # for path_picker, setting_key in (
        #     (self.ui.ctPathLineEdit, "SeptumAnnotator/ctPath"),
        #     (self.ui.segmentationPathLineEdit, "SeptumAnnotator/segmentationPath"),
        #     (self.ui.labelConfigPathLineEdit, "SeptumAnnotator/labelConfigPath"),
        #     (self.ui.lvAortaSkeletonPathLineEdit, "SeptumAnnotator/lvAortaSkeletonPath"),
        #     (self.ui.rvPaSkeletonPathLineEdit, "SeptumAnnotator/rvPaSkeletonPath"),
        # ):
        #     path_picker.settingKey = setting_key

        # Bekötjük a Slicer jelenetet
        uiWidget.setMRMLScene(slicer.mrmlScene)

        self.logic = SeptumAnnotatorLogic()
        
        # Eseménykezelők bekötése (Case)
        self.ui.ctPathLineEdit.currentPathChanged.connect(self._checkCanApply)
        self.ui.segmentationPathLineEdit.currentPathChanged.connect(self._checkCanApply)
        self.ui.labelConfigPathLineEdit.currentPathChanged.connect(self._checkCanApply)
        self.ui.lvAortaSkeletonPathLineEdit.currentPathChanged.connect(self._onSkeletonPathChanged)
        self.ui.rvPaSkeletonPathLineEdit.currentPathChanged.connect(self._onSkeletonPathChanged)
        self.ui.outputDirPathLineEdit.currentPathChanged.connect(self._updateExportButton)
        self.ui.outputDirPathLineEdit.currentPathChanged.connect(self._updateCaseControls)
        self.ui.configTablePathLineEdit.currentPathChanged.connect(self.onConfigTableChanged)
        self.ui.caseModeComboBox.currentIndexChanged.connect(self.onCaseModeChanged)
        self.ui.startGrindButton.clicked.connect(self.onStartGrind)
        self.ui.generateSkeletonCheckBox.toggled.connect(self._onGenerateSkeletonToggled)
        self.ui.loadCaseButton.clicked.connect(self.onLoadCaseButton)
        self.ui.structures3DOpacitySliderWidget.valueChanged.connect(
            lambda *_: self._applyStructures3D()
        )
        
        # Eseménykezelők bekötése (Seed)
        self.ui.seedStrategyComboBox.currentIndexChanged.connect(self._updateSeedControls)
        self.ui.regionComboBox.currentIndexChanged.connect(self._updateSeedControls)
        self.ui.loadSeedButton.clicked.connect(lambda: self.onLoadSeed(resetEdits=True))
        self.ui.seedCollapsibleButton.enabled = False
        self.ui.bandWidthSliderWidget.valueChanged.connect(self.onSeedParameterChanged)
        self.ui.regionComboBox.currentIndexChanged.connect(self.onSeedParameterChanged)
        self._updateSeedControls()

        # Eseménykezelők bekötése (Planes)
        # Mindkét kiáramlási szekció (rv - aorta, lv -pa) ugyanazt a logikát használja.
        for outflow in OUTFLOWS:
            # A lambda paramétere rögzíti az aktuális outflow értékét, hogy mivel lesz meghívva az eseménykezelő,
            # így a megfelelő panel kapja a megfelelő eseményt.
            self._w(outflow, "ModeComboBox").currentIndexChanged.connect(lambda *_, o=outflow: self.onModeChanged(o))
            self._w(outflow, "IndexSliderWidget").valueChanged.connect(lambda *_, o=outflow: self.onIndexSliderChanged(o))
            self._w(outflow, "StartAtMaxButton").clicked.connect(lambda *_, o=outflow: self.onStartAt(o, "upper"))
            self._w(outflow, "SetUpperButton").clicked.connect(lambda *_, o=outflow: self.onSetBound(o, "upper"))
            self._w(outflow, "StartAtMinButton").clicked.connect(lambda *_, o=outflow: self.onStartAt(o, "lower"))
            self._w(outflow, "SetLowerButton").clicked.connect(lambda *_, o=outflow: self.onSetBound(o, "lower"))
            self._w(outflow, "ResetButton").clicked.connect(lambda *_, o=outflow: self.onResetPlane(o))
            self._w(outflow, "TiltOverrideCheckBox").toggled.connect(lambda *_, o=outflow: self.onTiltChanged(o))
            self._w(outflow, "TiltAngleASliderWidget").valueChanged.connect(lambda *_, o=outflow: self.onTiltChanged(o))
            self._w(outflow, "TiltAngleBSliderWidget").valueChanged.connect(lambda *_, o=outflow: self.onTiltChanged(o))
            self._w(outflow, "ApplyMarkupPlaneButton").clicked.connect(lambda *_, o=outflow: self.onFreeHandApply(o))
            self._w(outflow, "LockCheckBox").toggled.connect(lambda checked, o=outflow: self.onLockToggled(o, checked))
        
        # Eseménykezelők bekötése (Connections)
        self.editor = self.ui.correctionSegmentEditorWidget
        self.editor.setMRMLScene(slicer.mrmlScene)
        # Egy editor node elég; újratöltéskor a meglévőt használjuk újra.
        self.editorNode = slicer.mrmlScene.GetFirstNodeByName("SeptumAnnotatorEditor") or \
            slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentEditorNode", "SeptumAnnotatorEditor")
        self.editor.setMRMLSegmentEditorNode(self.editorNode)  # enélkül az editor inaktív marad
        self.editor.setEffectNameOrder(["Islands", "Erase", "Paint", "Smoothing", "Scissors"])
        self.editor.unorderedEffectsVisible = False  # csak a felsorolt effektek látszanak
        
        # Eseménykezelők bekötése (Export)
        self.ui.exportPushButton.clicked.connect(self.onExportClicked)

        self.ui.caseCollapsibleButton.collapsed = False
        
        self.ui.seedCollapsibleButton.enabled = False
        self.ui.seedCollapsibleButton.collapsed = True
        
        self.ui.planesCollapsibleButton.enabled = False
        self.ui.planesCollapsibleButton.collapsed = True
        
        self.ui.correctionCollapsibleButton.enabled = False 
        self.ui.correctionCollapsibleButton.collapsed = True
        
        self._setDefaultValues()
        self._updateCaseControls()

    def cleanup(self):
        """Újratöltéskor és kilépéskor fut: az eset node-jait töröljük,
        különben az új logic nem tudna róluk, és a jelenetben maradnának."""
        if self.logic is not None and self.logic.case is not None:
            self.logic.case.removeNodes()
        self.removeObservers()

    
    # --- CASE ESEMÉNYKEZELŐK ---

    def onConfigTableChanged(self, *args) -> None:
        """Beolvassa és ellenőrzi a kiválasztott táblázatot; az eredményt a Grind panel mutatja."""
        self._grindSpecs, self._grindProblems = [], []
        path = self.ui.configTablePathLineEdit.currentPath
        if path:
            try:
                self._grindSpecs = readCaseTable(path)
                self._grindProblems = validateCases(self._grindSpecs)
            except (OSError, ValueError) as e:
                self._grindProblems = [str(e)]
            for problem in self._grindProblems:
                print(f"[GRIND] {problem}")
        self._updateCaseControls()

    def onStartGrind(self) -> None:
        self.onConfigTableChanged()
        if self._grindProblems:
            slicer.util.errorDisplay("The case table has problems; see the Grind panel.")
            return
        if not self._grindSpecs:
            slicer.util.errorDisplay("The case table contains no cases.")
            return
        if not self._confirmDiscardCurrent():
            return

        output_dir = self.ui.outputDirPathLineEdit.currentPath
        if not output_dir:
            slicer.util.errorDisplay("Select an output folder first.")
            return
        if self._isProtectedOutputDirectory(output_dir):
            slicer.util.errorDisplay("The output folder must be outside the extension folder.")
            return

        ids = [spec.case_id for spec in self._grindSpecs]
        manifest_path = os.path.join(output_dir, "manifest.csv")
        if os.path.isfile(manifest_path):
            try:
                _, rows = _readRows(manifest_path)
            except (OSError, ValueError) as e:
                slicer.util.errorDisplay(f"Could not read the manifest: {e}")
                return
            foreign = sorted(
                {row["case_id"] for row in rows if row.get("case_id")} - set(ids)
            )
            if foreign and not slicer.util.confirmYesNoDisplay(
                f"This output folder already has {len(foreign)} case(s) that are not in the "
                f"selected table (e.g. {foreign[0]}). Is this the right output folder?"
            ):
                return

        loaded = None
        with slicer.util.tryWithErrorDisplay("Could not open the manifest.", waitCursor=True):
            self._manifest = Manifest(manifest_path, ids)
            self._grindActive = True
            self._loadNextGrindCase()

    def _confirmDiscardCurrent(self) -> bool:
        """True, ha nincs elveszthető munka, vagy a felhasználó vállalja az elvesztését."""
        if self.logic.case is None or self._currentExported:
            return True
        return slicer.util.confirmYesNoDisplay(
            f"The current case ({self.logic.case.case_id}) has not been exported. Discard it?"
        )

    def _loadNextGrindCase(self) -> None:
        ids = [spec.case_id for spec in self._grindSpecs]
        next_id = self._manifest.nextCase(ids)
        if next_id is None:
            self._finishGrindSession()
            return

        spec = next(spec for spec in self._grindSpecs if spec.case_id == next_id)
        loaded = False
        with slicer.util.tryWithErrorDisplay(
            f"Failed to load {next_id}. The grind session stopped; fix or remove the row, "
            "then press Start / Resume.",
            waitCursor=True,
        ):
            self._loadCase(spec)
            self._manifest.update(next_id, "in_progress")
            loaded = True
        self._grindCurrent = spec if loaded else None
        if not loaded:
            self._grindActive = False
        self._updateCaseControls()

    def _finishGrindCase(self) -> None:
        """Az aktuális eset kész: manifest frissítése, majd a következő eset."""
        settings = self.logic.seedSettings
        fields = {
            "seconds": self._lastExportSeconds,
            "seed_strategy": settings.strategy,
            "region": settings.region,
            "d_mm": settings.d_mm,
        }
        for outflow, plane in self.logic.planes.items():
            fields.update({f"{outflow}_{key}": value for key, value in plane.toRecord().items()})
        try:
            self._manifest.update(
                self._grindCurrent.case_id,
                "done",
                **fields,
            )
        except PermissionError as e:
            slicer.util.errorDisplay(
                f"{e}\nThe mask is saved; press Export and next again after closing the file."
            )
            return
        self._loadNextGrindCase()

    def _finishGrindSession(self) -> None:
        """Minden eset kész: a jelenet és a szekciók kiürülnek."""
        total = len(self._grindSpecs)
        self._grindActive, self._grindCurrent = False, None
        if self.logic.case is not None:
            self.logic.case.removeNodes()
            self.logic.case = self.logic.septum = None
        for section in (
            self.ui.seedCollapsibleButton,
            self.ui.planesCollapsibleButton,
            self.ui.correctionCollapsibleButton,
        ):
            section.enabled, section.collapsed = False, True
        self._updateExportButton()
        slicer.util.infoDisplay(f"All cases done ({total}/{total}).")

    def onCaseModeChanged(self, *args) -> None:
        leaving_grind = (
            self._grindActive
            and self.ui.caseModeComboBox.currentText.lower() != "grind"
        )
        if leaving_grind:
            if not self._confirmDiscardCurrent():
                self._setSilently(self.ui.caseModeComboBox, "currentText", "grind")
                return
            self._grindActive, self._grindCurrent = False, None
        self._updateCaseControls()

    def _updateCaseControls(self, *args) -> None:
        """Frissíti a Case szekció mód szerinti láthatóságát és engedélyezését."""
        grind = self.ui.caseModeComboBox.currentText.lower() == "grind"
        self.ui.customWidget.visible = not grind
        self.ui.grindWidget.visible = grind

        specs, problems = self._grindSpecs, self._grindProblems
        has_dir = bool(self.ui.outputDirPathLineEdit.currentPath)
        active = self._grindActive
        self.ui.configTablePathLineEdit.enabled = not active
        self.ui.outputDirPathLineEdit.enabled = not active
        if active and self._manifest is not None:
            ids = [spec.case_id for spec in specs]
            done = self._manifest.counts(ids)["done"]
            current = self._grindCurrent.case_id if self._grindCurrent else "–"
            info = f"{done}/{len(ids)} done · current: {current}"
        elif not self.ui.configTablePathLineEdit.currentPath:
            info = "Select a case table (.csv)."
        elif problems:
            info = (
                f"{len(specs)} cases · {len(problems)} problem(s). First: {problems[0]}\n"
                "Full list in the Python console."
            )
        else:
            info = f"{len(specs)} cases · ready"
        self.ui.grindInfoLabel.text = info

        can_start = grind and bool(specs) and not problems and has_dir
        self.ui.startGrindButton.enabled = can_start and not active
        if active:
            self.ui.startGrindButton.toolTip = "A Grind session is already active."
        elif can_start:
            self.ui.startGrindButton.toolTip = ""
        elif not has_dir:
            self.ui.startGrindButton.toolTip = "Select an output folder first"
        else:
            self.ui.startGrindButton.toolTip = "Fix the problems in the case table first"

        self.ui.exportPushButton.text = "Export and next" if grind else "Export"
        self._updateExportButton()

    def _onSkeletonPathChanged(self, path):
        """Ha betallóznak egy fájlt, vegyük ki a pipát a generálásból."""
        lv_path = self.ui.lvAortaSkeletonPathLineEdit.currentPath
        rv_path = self.ui.rvPaSkeletonPathLineEdit.currentPath
        
        if lv_path or rv_path:
            self.ui.generateSkeletonCheckBox.blockSignals(True)
            self.ui.generateSkeletonCheckBox.checked = False
            self.ui.generateSkeletonCheckBox.blockSignals(False)
            
        self._checkCanApply()
        
    def _onGenerateSkeletonToggled(self, checked):
        # Generálás esetén a fájlválasztók inaktívak (az útvonalak megmaradnak, de nem használjuk őket)
        self.ui.lvAortaSkeletonPathLineEdit.enabled = not checked
        self.ui.rvPaSkeletonPathLineEdit.enabled = not checked
        self._checkCanApply()

    def _skeletonPaths(self):
        """(lv, rv) útvonalak, vagy (None, None), ha generálunk."""
        print(f"[DEBUG] Checking skeleton paths: generateSkeleton={self.ui.generateSkeletonCheckBox.checked}, lvPath={self.ui.lvAortaSkeletonPathLineEdit.currentPath}, rvPath={self.ui.rvPaSkeletonPathLineEdit.currentPath}")
        if self.ui.generateSkeletonCheckBox.checked:
            return None, None
        return (self.ui.lvAortaSkeletonPathLineEdit.currentPath,
            self.ui.rvPaSkeletonPathLineEdit.currentPath)

    def _checkCanApply(self, *args) -> None:
        missing = [name for name, w in (("CT", self.ui.ctPathLineEdit),
                        ("segmentation", self.ui.segmentationPathLineEdit),
                        ("label config", self.ui.labelConfigPathLineEdit))
                                        if not w.currentPath]
        lv, rv = self._skeletonPaths()
        if not self.ui.generateSkeletonCheckBox.checked and not (lv and rv):
            missing.append("both skeletons (or tick Generate Skeleton)")
        self.ui.loadCaseButton.enabled = not missing
        self.ui.loadCaseButton.toolTip = ("Load the case" if not missing
                                    else "Missing: " + ", ".join(missing))

    def _caseSpecFromUi(self) -> CaseSpec:
        """A Custom mód mezőiből állítja össze az esetleírást."""
        lv_path = self.ui.lvAortaSkeletonPathLineEdit.currentPath
        rv_path = self.ui.rvPaSkeletonPathLineEdit.currentPath
        return CaseSpec(
            ct_path=os.path.abspath(self.ui.ctPathLineEdit.currentPath),
            seg_path=os.path.abspath(self.ui.segmentationPathLineEdit.currentPath),
            label_config_path=os.path.abspath(self.ui.labelConfigPathLineEdit.currentPath),
            skeleton_lv_aorta_path=os.path.abspath(lv_path) if lv_path else "",
            skeleton_rv_pa_path=os.path.abspath(rv_path) if rv_path else "",
            generate_skeletons=self.ui.generateSkeletonCheckBox.checked,
            case_id=self.ui.caseIdLineEdit.text,
        )

    def _exportBlockers(self) -> list:
        """Az export akadályai; üres lista = exportálható."""
        blockers = []
        if self.logic.septum is None or self.logic.septum.base is None:
            blockers.append("load a seed")
        if not self.ui.outputDirPathLineEdit.currentPath:
            blockers.append("select an output folder")
        for outflow, plane in (self.logic.planes or {}).items():
            if not plane.locked:
                blockers.append(f"lock the {outflow} plane")
        return blockers

    def _updateExportButton(self, *args) -> None:
        blockers = self._exportBlockers()
        self.ui.exportPushButton.enabled = not blockers
        self.ui.exportPushButton.toolTip = "" if not blockers else "To export: " + ", ".join(blockers)

    def _loadCase(self, spec: CaseSpec) -> None:
        """Betölti az esetet, és alaphelyzetbe állítja a szekciókat. Hiba esetén kivételt dob."""
        self.logic.processCase(spec)
        self._buildStructure3DCheckBoxes()
        self._shownStage = None
        self._initPlaneControls()
        self.ui.seedCollapsibleButton.enabled = True
        self.ui.seedCollapsibleButton.collapsed = False
        self.ui.planesCollapsibleButton.enabled = False
        self.ui.planesCollapsibleButton.collapsed = True
        self.ui.correctionCollapsibleButton.enabled = False
        self.ui.correctionCollapsibleButton.collapsed = True
        self._currentExported = False
        self._updateExportButton()
        self._caseStart = time.monotonic()

    def onLoadCaseButton(self) -> None:
        with slicer.util.tryWithErrorDisplay("Failed to process the case.", waitCursor=True):
            self._loadCase(self._caseSpecFromUi())
        
    # --- SEED ESEMÉNYKEZELŐK ---
        
    def onSeedParameterChanged(self, *args):
        septum = self.logic.septum
        if septum is None or septum.base is None:  # még nem nyomták meg a Load Seed-et
            return
        self.onLoadSeed(resetEdits=False)
    
    def _seedOptions(self):
        """(strategy, region) a jelenlegi UI-állapotból. Sheetness esetén mindig band."""
        strategy = self.ui.seedStrategyComboBox.currentText.lower()
        region = "band" if strategy == "sheetness" else self.ui.regionComboBox.currentText.lower()
        return strategy, region

    def _updateSeedControls(self, *args):
        strategy, region = self._seedOptions()
        
        self.ui.regionComboBox.blockSignals(True)
        self.ui.regionComboBox.currentText = region
        self.ui.regionComboBox.blockSignals(False)
        
        self.ui.regionComboBox.enabled = strategy == "myocardium"
        self.ui.bandWidthSliderWidget.enabled = region in ("band", "band+hull")
        self.ui.thresholdSliderWidget.enabled = strategy == "sheetness"
            
    def onLoadSeed(self, resetEdits: bool = False) -> None:
        septum = self.logic.septum
        if resetEdits and septum.hasEdits():
            if not slicer.util.confirmYesNoDisplay("Reloading the seed discards your corrections. Continue?"):
                return
        strategy, region = self._seedOptions()
        with slicer.util.tryWithErrorDisplay("Failed to generate the seed.", waitCursor=True):
            self.logic.generateSeed(SeedSettings(
                strategy=strategy,
                region=region,
                d_mm=self.ui.bandWidthSliderWidget.value,
                threshold=self.ui.thresholdSliderWidget.value,
            ), 
                resetEdits=resetEdits)
            if resetEdits:  # csak a gombnál
                self.ui.planesCollapsibleButton.enabled = True
                self.ui.planesCollapsibleButton.collapsed = False
            
            self.editor.setSegmentationNode(self.logic.septum.node)
            self.editor.setSourceVolumeNode(self.logic.case.ct)
            self.editor.setCurrentSegmentID(self.logic.septum.segmentId)
            self._applyViewStage()
            self._updateExportButton()
            
    
    # --- PLANE ESEMÉNYKEZELŐK ---
    
    def _w(self, outflow, name):
        """Lekéri a megfelelő widgetet az outflow-prefix és a widgettípus alapján."""
        return getattr(self.ui, f"{outflow}{name}")

    def _plane(self, o) -> OutflowPlane:
        """A logikából lekéri az adott kiáramlási szekcióhoz tartozó OutflowPlane objektumot."""
        # A widget és a logika ugyanazokat az lvAorta/rvPa kulcsokat használja.
        return self.logic.planes[o]

    def _setSilently(self, widget, prop, value):
        """ Megakadályozza, hogy a widget állapotának változtatása eseményláncot indítson. """
        widget.blockSignals(True)
        try:
            setattr(widget, prop, value)
        finally:
            widget.blockSignals(False)
            
    def _initPlaneControls(self) -> None:
        """Az új eset betöltésekor inicializálja a plane beállító UI elemeket."""
        # Használat: a onLoadCaseButton eseménykezelőben, az eset sikeres betöltésekor.
        self._searching = {o: None for o in OUTFLOWS} # törli a keresési állapotokat
        for o in OUTFLOWS: # mindkét kiáramláshoz:
            p = self._plane(o) # lekéri a síkállapotot
            slider = self._w(o, "IndexSliderWidget") # lekéri a csúszkát
            slider.minimum = 0 # beállítja a minimumot
            slider.maximum = p.skeleton.max_index if p.skeleton else 0 # beállítja a maximumot a skeleton max_index alapján
            self._refresh(o) # panel frissítése

    def _refresh(self, o):
        """A widget állapotát a logika aktuális síkállapotához igazítja."""
        p = self._plane(o) # A logikától lekéri az aktuális síkállapotot
        searching = self._searching.get(o) # Éppen melyik határ keresése folyik

        # Checkboxok állapota: sík állapotból blokkolással
        self._setSilently(self._w(o, "TiltOverrideCheckBox"), "checked", p.tilt is not None)
        self._setSilently(self._w(o, "LockCheckBox"), "checked", p.locked)

        # Widgetek láthatósága: a kiválasztott módhoz tartozik, a többi widget rejtve marad.
        for name in ALL_WIDGETS: 
            self._w(o, name).visible = name in PLANE_WIDGETS.get(p.mode, set())

        # Widgetek engedélyezése: a sík állapotától függően
        editable = not p.locked
        self._w(o, "ModeComboBox").enabled = editable
        self._w(o, "IndexWidget").enabled = editable and p.skeleton is not None
        self._w(o, "SetUpperButton").enabled = editable and searching == "upper"
        self._w(o, "SetLowerButton").enabled = editable and searching == "lower"
        self._w(o, "TiltWidget").enabled = editable and p.gt_index is not None
        self._w(o, "TiltAngleASliderWidget").enabled = editable and p.tilt is not None
        self._w(o, "TiltAngleBSliderWidget").enabled = editable and p.tilt is not None
        self._w(o, "FreeHandWidget").enabled = editable
        self._w(o, "LockCheckBox").enabled = p.isResolved or p.locked

        # Információs szöveg: a keresés állapota + a sík állapota (mik vannak már beállítva)
        searching_text = f"Searching the {searching} bound · " if searching else ""
        self._w(o, "InfoLabel").text = searching_text + p.describe()
        
        self._applyViewStage()
        self._updateExportButton()

    def _viewStage(self):
        """None (nincs seed) | 'lvAorta' | 'rvPa' | 'review' — a zárolásokból."""
        septum = self.logic.septum
        if septum is None or septum.base is None:
            return None
        for outflow in OUTFLOWS:
            if not self.logic.planes[outflow].locked:
                return outflow
        return "review"

    def _showPlaneNode(self, o, visible: bool) -> None:
        """A sík node-ja: keresés közben az előnézet, egyébként a végleges sík."""
        p, searching = self._plane(o), self._searching.get(o)
        shown = (
            p.skeleton.planeAt(self._w(o, "IndexSliderWidget").value)
            if searching and p.skeleton is not None
            else p.plane
        )
        self.logic.scene.showPlane(
            o,
            shown,
            freeHand=p.mode == "free hand",
            locked=p.locked,
            visible=visible,
        )

    def _applyViewStage(self) -> None:
        stage = self._viewStage()
        for outflow in OUTFLOWS:
            self._showPlaneNode(outflow, visible=(stage == outflow))
        if stage is None or stage == self._shownStage:
            return
        self._shownStage = stage
        case, review = self.logic.case, stage == "review"

        display = case.segmentation.GetDisplayNode()
        if review:
            self._applyStructures3D()
        else:
            shown = STAGE_STRUCTURES[stage]
            for name, segment_id in case.segment_ids.items():
                visible = name in shown
                display.SetSegmentVisibility(segment_id, visible)
                display.SetSegmentVisibility3D(segment_id, visible)
                display.SetSegmentOpacity3D(segment_id, 1.0)
                display.SetSegmentVisibility2DFill(segment_id, True)
                display.SetSegmentVisibility2DOutline(segment_id, True)

        for outflow, model in self.logic.scene.skeletonModels.items():
            model.GetDisplayNode().SetVisibility(outflow == stage)
        self.logic.septum.node.GetDisplayNode().SetVisibility(review)

        slicer.app.layoutManager().setLayout(
            slicer.vtkMRMLLayoutNode.SlicerLayoutFourUpView
            if review
            else slicer.vtkMRMLLayoutNode.SlicerLayoutOneUp3DView
        )
        slicer.util.resetThreeDViews()

        self.ui.correctionCollapsibleButton.enabled = review
        self.ui.correctionCollapsibleButton.collapsed = not review

    def _buildStructure3DCheckBoxes(self) -> None:
        box = self.ui.structures3DGroupBox
        layout = box.layout() or qt.QGridLayout(box)
        for checkbox in self._structure3DBoxes.values():
            layout.removeWidget(checkbox)
            checkbox.deleteLater()
        self._structure3DBoxes = {}
        order = lambda name: (
            STRUCTURE_ORDER.index(name)
            if name in STRUCTURE_ORDER
            else len(STRUCTURE_ORDER)
        )
        for index, name in enumerate(sorted(self.logic.case.segment_ids, key=order)):
            checkbox = qt.QCheckBox(name)
            checkbox.checked = name in self._structures3D
            checkbox.toggled.connect(
                lambda checked, structure=name: self.onStructure3DToggled(
                    structure, checked
                )
            )
            layout.addWidget(checkbox, index // 4, index % 4)
            self._structure3DBoxes[name] = checkbox

    def onStructure3DToggled(self, name: str, checked: bool) -> None:
        (self._structures3D.add if checked else self._structures3D.discard)(name)
        self._applyStructures3D()

    def _applyStructures3D(self) -> None:
        """Review szakaszban: 2D-ben a review-struktúrák, 3D-ben a kijelöltek látszanak."""
        if self._shownStage != "review":
            return
        display = self.logic.case.segmentation.GetDisplayNode()
        display.SetAllSegmentsOpacity2DFill(0.6)
        opacity = self.ui.structures3DOpacitySliderWidget.value
        for name, segment_id in self.logic.case.segment_ids.items():
            in_2d = name in REVIEW_STRUCTURES
            in_3d = name in self._structures3D
            display.SetSegmentVisibility(segment_id, in_2d or in_3d)
            display.SetSegmentVisibility2DFill(segment_id, in_2d)
            display.SetSegmentVisibility2DOutline(segment_id, in_2d)
            display.SetSegmentVisibility3D(segment_id, in_3d)
            display.SetSegmentOpacity3D(segment_id, opacity)

    def onModeChanged(self, o):
        """A combo box változásának eseménykezelője"""
        p = self._plane(o)
        mode = self._w(o, "ModeComboBox").currentText.lower()
        # Szabadkézi módhoz először biztosítunk egy kiinduló síkot, amit a felhasználó
        # a markup nézetben elmozdíthat.
        if mode == "free hand" and p.free_hand is None:
            self.logic.scene.placePlaneNode(
                o,
                p.plane or self.logic.defaultPlane(o),
            )
        p.mode = mode
        self._searching[o] = None
        self._planeChanged(o)

    def onStartAt(self, o, which):
        """A Start at Max/Min gomb eseménykezelője: a csúszka mozgatása a skeleton határához."""
        p = self._plane(o)
        p.tilt = None  # a dőlés a korábbi GT-indexhez tartozott
        # A keresés csak előnézetet mozgat; a határ csak a Set gomb megnyomásakor rögzül.
        self._searching[o] = which
        self._w(o, "IndexSliderWidget").value = p.skeleton.max_index if which == "upper" else 0
        self._planeChanged(o)

    def onIndexSliderChanged(self, o):
        """A csúszka mozgatásának eseménykezelője, ha éppen keresés folyik, frissíti az előnézetet."""
        if self._searching.get(o):
            # A csúszka mozgatása nem vágja újra a seedet, csak a jelölt síkot frissíti.
            self._refresh(o)  # csak az előnézet mozog, a seed nem változik

    def onSetBound(self, o, which):
        """A Set Upper/Lower gomb eseménykezelője: a csúszka aktuális értékét rögzíti a sík állapotában."""
        with slicer.util.tryWithErrorDisplay("Could not set the bound."):
            # A rögzített határ az OutflowPlane állapotába kerül.
            self._plane(o).setBound(which, int(self._w(o, "IndexSliderWidget").value))
        self._searching[o] = None # A keresés befejeződött
        self._planeChanged(o)

    def onResetPlane(self, o):
        """A Reset gomb eseménykezelője: a sík állapotát visszaállítja alapállapotba, nincsen keresés, frissíti a felületet, újravágja."""
        # A reset csak a mentett síkparamétereket törli; a seed újravágása
        # az eseménykezelő közös útján történik.
        self._plane(o).reset()
        self._searching[o] = None
        self._planeChanged(o)

    def onTiltChanged(self, o):
        """A TiltOverrideCheckBox és a két dőléscsúszka eseménykezelője: a sík állapotát frissíti, újravágja a seedet."""
        on = self._w(o, "TiltOverrideCheckBox").checked
        self._plane(o).tilt = (self._w(o, "TiltAngleASliderWidget").value,
                            self._w(o, "TiltAngleBSliderWidget").value) if on else None
        self._planeChanged(o) # Az újravágás miatt néha lassú lehet.

    def onFreeHandApply(self, o):
        """A Free-Hand Apply gomb eseménykezelője: a Slicer markup aktuális helyzetét végleges, RAS-alapú Plane-ként mentjük."""
        self._plane(o).free_hand = self.logic.scene.readPlaneNode(o)
        self._planeChanged(o)

    def onLockToggled(self, o, checked):
        """A LockCheckBox eseménykezelője: a sík állapotát zárolja, ha érvényes sík esetén zárolja vagy feloldja a síkot."""
        p = self._plane(o)
        # Csak feloldott és érvényes sík zárható le, 
        # a markup interakciója ilyenkor azonnal letiltódik.
        if checked and not p.isResolved:
            slicer.util.warningDisplay("Set both bounds (or apply a free-hand plane) before locking.")
        else:
            p.locked = checked
        self._refresh(o)  # a refresh visszaírja a pipát az állapotból

    def _planeChanged(self, o):
        """A jelenlegi plane alapján újravágja a seedet és frissíti a felületet."""
        # Minden végleges módosítás után a seedet minden aktív sík metszetével frissítjük.
        self.logic.recutSeed()  # seed = alap ∩ minden végleges sík alatti tartomány
        self._refresh(o)
    
    # --- EXPORT ESEMÉNYKEZELŐK ---

    def _isProtectedOutputDirectory(self, output_dir: str) -> bool:
        module_dir = os.path.dirname(os.path.abspath(__file__))
        protected_dirs = [module_dir]
        repo_dir = module_dir
        while True:
            if os.path.exists(os.path.join(repo_dir, ".git")):
                protected_dirs.append(repo_dir)
                break
            parent_dir = os.path.dirname(repo_dir)
            if parent_dir == repo_dir:
                break
            repo_dir = parent_dir

        output_dir_abs = os.path.abspath(output_dir)
        for protected_dir in protected_dirs:
            try:
                common_dir = os.path.commonpath([output_dir_abs, protected_dir])
            except ValueError:
                continue
            if os.path.normcase(common_dir) == os.path.normcase(protected_dir):
                return True
        return False

    def _exportCurrentCase(self) -> Optional[str]:
        """Elmenti az aktuális eset maszkját. Siker: a fájl útvonala; hiba vagy mégse: None."""
        blockers = self._exportBlockers()
        if blockers:
            slicer.util.errorDisplay("Cannot export yet: " + ", ".join(blockers) + ".")
            return None

        output_dir = self.ui.outputDirPathLineEdit.currentPath
        if self._isProtectedOutputDirectory(output_dir):
            slicer.util.errorDisplay("The output folder must be outside the extension folder.")
            return None

        if not self.logic.case or not self.logic.septum:
            return None

        case_id = self.logic.case.case_id or "unknown"
        os.makedirs(output_dir, exist_ok=True)
        file_path = os.path.join(output_dir, f"septum_{case_id}.nii.gz")
        if os.path.exists(file_path) and not slicer.util.confirmYesNoDisplay(
            f"The file already exists:\n{file_path}\nOverwrite it?"
        ):
            return None

        path = None
        temp_labelmap = None
        try:
            with slicer.util.tryWithErrorDisplay("Failed to export septum.", waitCursor=True):
                self.logic.recutSeed()
                temp_labelmap = slicer.mrmlScene.AddNewNodeByClass(
                    "vtkMRMLLabelMapVolumeNode", "temp_export"
                )
                import vtk
                segment_ids = vtk.vtkStringArray()
                segment_ids.InsertNextValue(self.logic.septum.segmentId)
                slicer.modules.segmentations.logic().ExportSegmentsToLabelmapNode(
                    self.logic.septum.node,
                    segment_ids,
                    temp_labelmap,
                    self.logic.case.ct
                )

                if not slicer.util.saveNode(temp_labelmap, filename=file_path):
                    raise RuntimeError(f"saveNode failed for {file_path}")
                path = file_path
        finally:
            if temp_labelmap is not None:
                slicer.mrmlScene.RemoveNode(temp_labelmap)
        return path

    def onExportClicked(self) -> None:
        path = self._exportCurrentCase()
        if path is None:
            return
        self._currentExported = True
        self._lastExportSeconds = (
            round(time.monotonic() - self._caseStart)
            if self._caseStart is not None
            else None
        )
        if self._grindActive:
            self._finishGrindCase()
        else:
            minutes = (self._lastExportSeconds or 0) / 60
            slicer.util.infoDisplay(f"Septum exported to {path} ({minutes:.1f} min).")


import numpy as np

#
# SeptumAnnotatorLogic
#

class SeptumAnnotatorLogic(ScriptedLoadableModuleLogic):
    case: CaseData
    septum: SeptumData
    
    def __init__(self) -> None:
        ScriptedLoadableModuleLogic.__init__(self)
        self.case = None
        self.septum = None
        self.planes = None
        self.scene = None        
        self.seedSettings = None
    # --- CASE LOGIKA ---

    def processCase(self, spec: CaseSpec) -> None:
        """Betölti a CT-t és a szegmentációt, és megjeleníti őket."""
        print(
            f"[DEBUG] Processing case with spec: {spec}"
        )
        new_case = CaseData(spec)

        self.seedSettings = None
        if self.case is not None:  # az előző esetet csak sikeres betöltés után dobjuk el
            self.case.removeNodes()
        self.case = new_case
        self.septum = SeptumData(self.case)  # egy seed esetenként
        # A síkállapot az esethez tartozik, ezért seed-paraméter módosításakor
        # nem szabad új OutflowPlane objektumokkal felülírni.
        # Minden kiáramlási szekció saját, tartós döntési állapotot kap.
        self.planes = {
            outflow: OutflowPlane(skeleton=self.case.skeletons.get(outflow))
            for outflow in OUTFLOWS
        }
        self.scene = PlaneNodes(self.case)
        # A sík-node-ok csak egyszer jönnek létre az eset betöltésekor.
        self.scene._ensurePlaneNodes()
        
        # Szegmensek megjelenítésének beállítása: 2D-ben 40% kitöltés, 60% kontúr, csak a kötelező struktúrák látszanak
        disp = self.case.segmentation.GetDisplayNode()
        disp.SetAllSegmentsOpacity2DFill(0.6)
        disp.SetAllSegmentsOpacity2DOutline(0.9)
        disp.SetAllSegmentsVisibility(False)
        for name in REQUIRED_STRUCTURES:
            disp.SetSegmentVisibility(self.case.segment_ids[name], True)
    
        # Skeleton-ok megjelenítése, eleve RAS koordinátákban, a fájlokban LPS-ben vannak tárolva
        # Generálási módban a skeletons szótár üres lehet, ezért csak a meglévőket rajzoljuk ki.
        for outflow, name in (("lvAorta", "Skeleton_lv_aorta"), ("rvPa", "Skeleton_rv_pa")):
            skeleton = self.case.skeletons.get(outflow)
            if skeleton is not None:
                self.case.track(self.scene.addSkeletonLine(outflow, name, skeleton.points))

        # Slicer nézetek frissítése 
        slicer.app.layoutManager().setLayout(slicer.vtkMRMLLayoutNode.SlicerLayoutFourUpView)
        slicer.util.setSliceViewerLayers(background=self.case.ct, label=None, fit=True)
        self.case.segmentation.CreateClosedSurfaceRepresentation()
        slicer.util.resetThreeDViews()
        
        print(f"Case loaded: {os.path.basename(spec.ct_path)} "
                     f"(Generate Skeletons: {spec.generate_skeletons})")
        
    # --- SEED LOGIKA ---

    def generateSeed(self, settings: SeedSettings, resetEdits: bool) -> None:
        self.seedSettings = settings
        if settings.strategy == "myocardium":
            if settings.region == "hull":
                region = self.case.hull()
            elif settings.region == "band":
                region = self._band(settings.d_mm)
            elif settings.region == "band+hull":
                region = self._band(settings.d_mm) & self.case.hull()
            else:
                raise ValueError(f"Unknown region: {settings.region}")
            base = self.case.mask("myo") & region
        elif settings.strategy == "sheetness":
            strategy = self.case.sheetness() > settings.threshold       # a térkép tárolt, a küszöb gyors
            base = strategy & self._band(settings.d_mm)
        else:
            raise ValueError(f"Unknown seed strategy: {settings.strategy}")
        
        self.septum.setBase(base, resetEdits=resetEdits)
        
        self.recutSeed()
    
    def _band(self, d_mm: float) -> np.ndarray:
        return (self.case.distanceMap("lv") <= d_mm) & (self.case.distanceMap("rv") <= d_mm)

    # --- PLANE LOGIKA ---
    
    def defaultPlane(self, key) -> Plane:
        """A skeleton utolsó pontjánál létrehoz egy alapértelmezett síkot, az adott kiáramlási szekcióhoz."""
        # Használat: az onModeChanged eseménykezlőben, mikor free-hand módba váltunk, de még nincs korábban elmentett free-hand sík.
        skeleton = self.planes[key].skeleton
        if skeleton is None:
            raise ValueError(f"No skeleton is available for {key}.")
        return skeleton.planeAt(skeleton.max_index)
    
    def recutSeed(self) -> None:
        """Az alap-seedet levágja, hogy a végleges síkok alatti tartomány maradjon."""
        if self.septum  is None or self.septum.base is None:
            return
        
        self.septum.syncEdits()

        planes = [p.plane for p in self.planes.values() if p.plane is not None]
        self.septum.compose(
            self.case.ijkToRas(),
            planes,
            exclude=self.case.chambers(),
        )
#
# SeptumAnnotatorTest
#

class SeptumAnnotatorTest(ScriptedLoadableModuleTest):
    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        self.setUp()
        self.test_placeholder()

    def test_placeholder(self):
        self.delayDisplay("No tests yet")
