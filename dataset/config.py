"""Shared dataset settings. Change values here, not inside scripts.

The network is L-Town, from the BattLeDIM competition: 782 junctions, 905 pipes, 3 pressure valves,
1 pump and 1 tank, observed by 33 pressure sensors, 2 inlet flow meters, 1 pump flow meter and 1 tank level.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "raw"            # public benchmarks (git-ignored)
DATA_DIR = ROOT / "data"          # generated datasets (git-ignored)

TIMESTEP_S = 1800                 # 30 min: one frame per half-hour
STEPS_PER_DAY = 86400 // TIMESTEP_S

# Event classes, in the order the classifier uses them (matches the project report).
CLASSES = [
    "burst",                # sudden pressure drop + flow jump  -> critical
    "growing_leak",         # leak flow rising over hours/days -> high
    "background_leak",      # small stable extra flow         -> medium
    "unusual_consumption",  # temporary demand rise, no leak  -> info
    "operational_change",   # pump / valve / reservoir head change -> ignored
    "sensor_fault",         # stuck, drifting or dead sensor  -> maintenance
]
PRIORITY = {
    "burst": "critical",
    "growing_leak": "high",
    "background_leak": "medium",
    "unusual_consumption": "info",
    "operational_change": "ignore",
    "sensor_fault": "maintenance",
}
LEAK_CLASSES = {"burst", "growing_leak", "background_leak"}

LTOWN_INP = ROOT / "L-TOWN.inp"
LTOWN_RAW = RAW_DIR / "battledim"
LTOWN_DATA = DATA_DIR / "ltown"
# Sensors of the BattLeDIM SCADA system (dataset_configuration.yaml).
LTOWN_PRESSURE = ("n1 n4 n31 n54 n105 n114 n163 n188 n215 n229 n288 n296 n332 n342 n410 n415 n429 n458 n469 "
                  "n495 n506 n516 n519 n549 n613 n636 n644 n679 n722 n726 n740 n752 n769").split()
LTOWN_INLETS = ["p227", "p235"]   # flow meters behind the two reservoirs
LTOWN_PUMP = "PUMP_1"             # flow meter of the pump that fills the tank
LTOWN_TANK = "T1"                 # tank level sensor
LTOWN_METERS = [*LTOWN_INLETS, LTOWN_PUMP, LTOWN_TANK]
# Noise of one 30-min mean. The BattLeDIM sensors are almost noise-free; we keep a margin.
LTOWN_PRESSURE_NOISE_M = 0.03
LTOWN_FLOW_NOISE_REL = 0.005
