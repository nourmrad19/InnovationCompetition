"""Download the public leak-detection benchmarks into dataset/raw/.

    python -m dataset.fetch            # LeakDB Hanoi benchmark + BattLeDIM network/labels
    python -m dataset.fetch --scada    # also BattLeDIM 2018/2019 SCADA CSVs from Zenodo

Sources (all open):
  * LeakDB  - https://github.com/KIOS-Research/LeakDB  (Hanoi_CMH benchmark, 10 scenarios, 1 year, 30 min)
  * BattLeDIM - https://github.com/KIOS-Research/BattLeDIM (L-Town network + true leak list)
  * BattLeDIM SCADA - Zenodo record 4017659 (large; optional)

On Huawei Cloud: run this once in a ModelArts notebook and copy dataset/raw/ to OBS
(see docs/huawei-migration.md, "Dataset on OBS").
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from dataset.config import RAW_DIR

LEAKDB_REPO = "https://github.com/KIOS-Research/LeakDB"
BATTLEDIM_REPO = "https://github.com/KIOS-Research/BattLeDIM"
BATTLEDIM_SCADA = {
    "2018_SCADA.xlsx": "https://zenodo.org/records/4017659/files/2018_SCADA.xlsx?download=1",
    "2019_SCADA.xlsx": "https://zenodo.org/records/4017659/files/2019_SCADA.xlsx?download=1",
}


def _sparse_clone(repo: str, folder: str, dest: Path) -> None:
    """Clone only one folder of a GitHub repo (keeps downloads small)."""
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse", repo, str(dest)], check=True)
    subprocess.run(["git", "-C", str(dest), "sparse-checkout", "set", folder], check=True)


def fetch_leakdb() -> Path:
    out = RAW_DIR / "leakdb_hanoi"
    if (out / "Scenario-1").exists():
        print("LeakDB already present:", out)
        return out
    with tempfile.TemporaryDirectory() as tmp:
        _sparse_clone(LEAKDB_REPO, "CCWI-WDSA2018/Benchmarks", Path(tmp) / "repo")
        zpath = Path(tmp) / "repo/CCWI-WDSA2018/Benchmarks/Hanoi_CMH.zip"
        out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(out)
    print("LeakDB extracted to", out)
    return out


def fetch_battledim(scada: bool = False) -> Path:
    out = RAW_DIR / "battledim"
    out.mkdir(parents=True, exist_ok=True)
    if not (out / "L-TOWN.inp").exists():
        with tempfile.TemporaryDirectory() as tmp:
            _sparse_clone(BATTLEDIM_REPO, "Scoring Algorithm/competition_data", Path(tmp) / "repo")
            src = Path(tmp) / "repo/Scoring Algorithm/competition_data"
            for name in ("L-TOWN.inp", "leakages_info.yalm"):
                shutil.copy(src / name, out / name)
    if scada:
        for name, url in BATTLEDIM_SCADA.items():
            if not (out / name).exists():
                print("downloading", name, "(large)")
                urllib.request.urlretrieve(url, out / name)
    print("BattLeDIM files in", out)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scada", action="store_true", help="also download BattLeDIM SCADA from Zenodo")
    args = ap.parse_args()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    fetch_leakdb()
    fetch_battledim(scada=args.scada)


if __name__ == "__main__":
    main()
