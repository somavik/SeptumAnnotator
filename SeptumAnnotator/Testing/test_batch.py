import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from SeptumAnnotatorLib.batch import Manifest, readCaseTable, validateCases


def main():
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "data"))
        for filename in ("ct.nii.gz", "seg.nii.gz", "lv.npz", "rv.npz"):
            with open(os.path.join(d, "data", filename), "w"):
                pass
        with open(os.path.join(d, "labels.json"), "w", encoding="utf-8") as file:
            file.write('{"lv": 1, "rv": 2, "myo": 5, "aorta": 6, "pa": 7}')

        header = "case_id;ct_path;seg_path;label_config;skeleton_lv_aorta;skeleton_rv_pa\n"
        row = "{id};data/ct.nii.gz;data/{seg};labels.json;data/lv.npz;data/rv.npz\n"

        with open(os.path.join(d, "t.csv"), "w", encoding="utf-8-sig") as file:
            file.write(
                header
                + row.format(id="a", seg="seg.nii.gz")
                + row.format(id="b", seg="missing.nii.gz")
                + ";;;;;\n"
            )
        specs = readCaseTable(os.path.join(d, "t.csv"))
        assert [spec.case_id for spec in specs] == ["a", "b"]
        assert os.path.isabs(specs[0].ct_path) and os.path.isfile(specs[0].ct_path)
        problems = validateCases(specs)
        assert len(problems) == 1 and "missing.nii.gz" in problems[0]

        with open(os.path.join(d, "t2.csv"), "w", encoding="utf-8") as file:
            file.write(
                header.replace(";", ",")
                + (row.format(id="a", seg="seg.nii.gz") * 2).replace(";", ",")
            )
        assert any(
            "duplicate" in problem
            for problem in validateCases(readCaseTable(os.path.join(d, "t2.csv")))
        )

        manifest_path = os.path.join(d, "out", "manifest.csv")
        case_ids = ["a", "b", "c"]
        manifest = Manifest(manifest_path, case_ids)
        with open(manifest_path, encoding="utf-8") as manifest_file:
            assert next(manifest_file).strip() == (
                "case_id;status;seconds;updated_at;seed_strategy;region;d_mm;"
                + ";".join(
                    f"{outflow}_{field}"
                    for outflow in ("lvAorta", "rvPa")
                    for field in (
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
                )
            )
        assert manifest.nextCase(case_ids) == "a"
        manifest.update(
            "a",
            "done",
            seconds=312,
            seed_strategy="myocardium",
            region="hull",
            d_mm=5.0,
            lvAorta_mode="skeleton",
            lvAorta_gt_index=41.5,
            rvPa_tilt_override=False,
            rvPa_point_ras=None,
        )
        manifest.update("b", "in_progress")
        manifest.update(
            "c",
            "done",
            lvAorta_mode="skeleton",
            lvAorta_gt_index=41.5,
            lvAorta_tilt_override=False,
        )
        resumed = Manifest(manifest_path, case_ids)
        assert resumed.status("a") == "done" and resumed.rows["a"]["seconds"] == "312"
        assert resumed.rows["a"]["lvAorta_gt_index"] == "41.5"
        assert resumed.rows["a"]["rvPa_tilt_override"] == "False"
        assert resumed.rows["a"]["rvPa_point_ras"] == ""
        assert resumed.rows["c"]["lvAorta_gt_index"] == "41.5"
        assert resumed.rows["c"]["rvPa_mode"] == ""
        assert resumed.nextCase(case_ids) == "b"
        assert resumed.counts(case_ids) == {"todo": 0, "in_progress": 1, "done": 2}
        assert not [
            filename
            for filename in os.listdir(os.path.dirname(manifest_path))
            if filename.endswith(".tmp")
        ]

        legacy_path = os.path.join(d, "legacy", "manifest.csv")
        os.makedirs(os.path.dirname(legacy_path))
        with open(legacy_path, "w", newline="", encoding="utf-8") as legacy_file:
            legacy_file.write(
                "case_id;status;seconds;updated_at;seed_strategy;region;d_mm\n"
                "legacy;done;;;;;\n"
            )
        legacy = Manifest(legacy_path, ["legacy"])
        assert legacy.status("legacy") == "done"
        assert legacy.rows["legacy"]["lvAorta_mode"] == ""

    test_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(test_dir, "..", ".."))
    train_cases_path = os.path.join(repo_root, "train_cases.csv")
    if os.path.isfile(train_cases_path):
        specs = readCaseTable(train_cases_path)
        problems = validateCases(specs)
        assert not problems, "\n".join(problems)
        print(f"train_cases.csv: {len(specs)} cases validated")

    print("OK")


if __name__ == "__main__":
    main()
