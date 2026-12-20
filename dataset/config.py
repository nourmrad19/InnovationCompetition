"""Shared dataset settings. Change values here, not inside scripts."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "raw"            # public benchmarks (git-ignored)
DATA_DIR = ROOT / "data"          # generated datasets (git-ignored)
NETWORK_INP = ROOT / "Hanoi_CMH.inp"   # same network as the LeakDB benchmark

TIMESTEP_S = 1800                 # 30 min, same as LeakDB
STEPS_PER_DAY = 86400 // TIMESTEP_S
SIM_DAYS = 7
REFERENCE_DAYS = 3                # days used as "normal" reference before an event
INLET_LINK = "1"                  # pipe leaving the reservoir = district inlet flow meter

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

# Measurement noise of a low-cost station (see docs/architecture.md).
PRESSURE_NOISE_M = 0.10   # metres of water column
FLOW_NOISE_REL = 0.01     # 1 % of reading
