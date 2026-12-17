"""Builds a tiny synthetic FAERS-shaped quarter set so the whole pipeline runs in CI without
downloading anything. The fixture plants one obvious signal (DRUGX -> Pancreatitis)."""
import random
from pathlib import Path

import pytest
import yaml

from signalscout import config

HEAD = {
    "DEMO": "primaryid$caseid$caseversion$i_f_code$event_dt$mfr_dt$init_fda_dt$fda_dt$rept_cod$auth_num$mfr_num$mfr_sndr$lit_ref$age$age_cod$age_grp$sex$e_sub$wt$wt_cod$rept_dt$to_mfr$occp_cod$reporter_country$occr_country",
    "DRUG": "primaryid$caseid$drug_seq$role_cod$drugname$prod_ai$val_vbm$route$dose_vbm$cum_dose_chr$cum_dose_unit$dechal$rechal$lot_num$exp_dt$nda_num$dose_amt$dose_unit$dose_form$dose_freq",
    "REAC": "primaryid$caseid$pt$drug_rec_act",
    "OUTC": "primaryid$caseid$outc_cod",
    "THER": "primaryid$caseid$dsg_drug_seq$start_dt$end_dt$dur$dur_cod",
    "INDI": "primaryid$caseid$indi_drug_seq$indi_pt",
    "RPSR": "primaryid$caseid$rpsr_cod",
}
DRUGS = ["DRUGX 10 MG TABLET", "DRUGY", "DRUGZ INJECTION", "DRUGW"]
EVENTS = ["Nausea", "Headache", "Rash", "Fatigue", "Dizziness"]


def write_quarter(root: Path, yy: int, q: int, start_case: int, n: int, rng: random.Random):
    d = root / f"20{yy}Q{q}" / "ASCII"
    d.mkdir(parents=True)
    rows = {k: [v] for k, v in HEAD.items()}
    for i in range(n):
        cid = start_case + i
        pid = f"{cid}1"
        drug = rng.choice(DRUGS)
        p_panc = 0.4 if drug.startswith("DRUGX") else 0.03   # background rate for other drugs
        pt = "Pancreatitis" if rng.random() < p_panc else rng.choice(EVENTS)
        rows["DEMO"].append(f"{pid}${cid}$1$I$20{yy}0{q}05$$20{yy}0{q}01$20{yy}0{q}10$EXP$$$$$"
                            f"{rng.randint(18, 90)}$YR$$" + rng.choice("MF") + "$Y$$$$$MD$US$US")
        rows["DRUG"].append(f"{pid}${cid}$1$PS${drug}$$1$ORAL$$$$Y$$$$$$$$")
        rows["REAC"].append(f"{pid}${cid}${pt}$")
        if rng.random() < 0.3:
            rows["OUTC"].append(f"{pid}${cid}$HO")
        rows["THER"].append(f"{pid}${cid}$1$20{yy}0{q}01$$$")
        rows["INDI"].append(f"{pid}${cid}$1$Hypertension")
        rows["RPSR"].append(f"{pid}${cid}$CSM")
    for k, lines in rows.items():
        (d / f"{k}{yy}Q{q}.txt").write_text("\n".join(lines) + "\n", encoding="latin-1")
    (root / f"20{yy}Q{q}" / "Deleted").mkdir()
    (root / f"20{yy}Q{q}" / "Deleted" / f"DELETE{yy}Q{q}.txt").write_text(f"{start_case}\n")


@pytest.fixture(scope="session")
def pipeline_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("ss")
    rng = random.Random(7)
    for k, (yy, q) in enumerate([(26, 1), (26, 2)]):
        write_quarter(root / "raw", yy, q, 1000 + k * 1000, 400, rng)
    cfg = yaml.safe_load((config.ROOT / "configs" / "settings.yaml").read_text())
    cfg["data_dir"] = str(root)
    cfg["db_path"] = str(root / "test.duckdb")
    cfg["faers"]["quarters"] = ["2026Q1", "2026Q2"]
    p = root / "settings.yaml"
    p.write_text(yaml.safe_dump(cfg))
    mp = pytest.MonkeyPatch()
    mp.setenv("SIGNALSCOUT_CONFIG", str(p))
    config.settings.cache_clear()
    yield root
    mp.undo()
    config.settings.cache_clear()
