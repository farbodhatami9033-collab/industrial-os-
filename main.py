"""
Industrial OS — Railway deployment
Self-contained: built-in simulator + in-memory storage + static dashboard
No MQTT, no InfluxDB needed.
"""
import json
import math
import os
import random
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

import numpy as np
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Industrial OS", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ── Machine definitions ───────────────────────────────────────────────────────
MACHINES = [
    {"id": "robot_arm_1",    "name": "Robot Arm A1",     "type": "robot", "line": "line_1", "base_temp": 45.0, "cycle_time": 12, "wear_rate": 0.00015},
    {"id": "robot_arm_2",    "name": "Robot Arm A2",     "type": "robot", "line": "line_1", "base_temp": 48.0, "cycle_time": 10, "wear_rate": 0.00020},
    {"id": "robot_welder_1", "name": "Welding Robot W1", "type": "robot", "line": "line_2", "base_temp": 75.0, "cycle_time": 20, "wear_rate": 0.00030},
    {"id": "cnc_mill_1",     "name": "CNC Mill M1",      "type": "cnc",   "line": "line_2", "base_temp": 55.0, "cycle_time": 30, "wear_rate": 0.00010},
    {"id": "cnc_lathe_1",    "name": "CNC Lathe L1",     "type": "cnc",   "line": "line_3", "base_temp": 50.0, "cycle_time": 25, "wear_rate": 0.00015},
]

# ── In-memory state ───────────────────────────────────────────────────────────
machine_state = {
    m["id"]: {
        "total_cycles": random.randint(500, 3000),
        "wear_level":   random.uniform(0.05, 0.35),
        "last_maintenance": random.randint(200, 800),
        "status": "running",
    }
    for m in MACHINES
}

latest: dict = {}
history: dict = defaultdict(lambda: defaultdict(lambda: deque(maxlen=300)))
TRACKED = ["temperature_c", "vibration_mm_s", "current_a", "wear_level", "health_score"]


def simulate_tick():
    for m in MACHINES:
        mid = m["id"]
        s = machine_state[mid]
        s["total_cycles"] += 1
        s["wear_level"] = min(1.0, s["wear_level"] + m["wear_rate"])
        s["last_maintenance"] += 1
        wear = s["wear_level"]

        temperature = m["base_temp"] + wear * 20 + random.gauss(0, 1.5) + (random.uniform(5, 15) if random.random() < 0.02 else 0)
        vibration   = round(random.gauss(2.5 + wear * 8, 0.5 + wear * 1.5), 3)
        current     = round(random.gauss(12 + wear * 6, 0.8), 2)
        cycle_time  = m["cycle_time"] * (1 + wear * 0.3) + random.gauss(0, 0.5)

        if random.random() < 0.005 * (1 + wear * 3):
            s["status"] = "fault"
        elif s["status"] == "fault" and random.random() < 0.3:
            s["status"] = "running"

        health_score = max(0, round(100 - wear * 60 - s["last_maintenance"] / 5000 * 20, 1))
        cycles_to_maint = max(0, int((0.85 - wear) / m["wear_rate"])) if wear < 0.85 else 0
        urgency = "critical" if wear > 0.8 else "high" if wear > 0.65 else "medium" if wear > 0.45 else "low"

        payload = {
            "machine_id": mid, "machine_name": m["name"],
            "machine_type": m["type"], "line": m["line"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": s["status"],
            "metrics": {
                "temperature_c":  round(temperature, 2),
                "vibration_mm_s": vibration,
                "current_a":      current,
                "cycle_time_s":   round(cycle_time, 2),
                "total_cycles":   s["total_cycles"],
                "wear_level":     round(wear, 4),
            },
            "maintenance": {
                "health_score":               health_score,
                "cycles_to_maintenance":      cycles_to_maint,
                "last_maintenance_cycles_ago": s["last_maintenance"],
                "maintenance_urgency":        urgency,
            },
        }
        latest[mid] = payload
        ts = datetime.now(timezone.utc).isoformat()
        history[mid]["temperature_c"].append({"time": ts, "value": round(temperature, 2)})
        history[mid]["vibration_mm_s"].append({"time": ts, "value": vibration})
        history[mid]["current_a"].append({"time": ts, "value": current})
        history[mid]["wear_level"].append({"time": ts, "value": round(wear, 4)})
        history[mid]["health_score"].append({"time": ts, "value": health_score})


def simulator_loop():
    print("✅ Simulator started")
    while True:
        simulate_tick()
        time.sleep(2)


threading.Thread(target=simulator_loop, daemon=True).start()

# ── API ───────────────────────────────────────────────────────────────────────
@app.get("/api/machines")
def list_machines():
    return {"count": len(latest), "machines": list(latest.values())}

@app.get("/api/machines/{machine_id}")
def get_machine(machine_id: str):
    return latest.get(machine_id, {})

@app.get("/api/machines/{machine_id}/history")
def get_history(machine_id: str, field: str = "temperature_c", hours: int = 1):
    data = list(history[machine_id].get(field, []))
    step = max(1, len(data) // 200)
    return {"machine_id": machine_id, "field": field, "data": data[::step]}

@app.get("/api/maintenance/alerts")
def alerts():
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    result = [
        {"machine_id": mid, "machine_name": d["machine_name"], "line": d["line"],
         "urgency": d["maintenance"]["maintenance_urgency"],
         "health_score": d["maintenance"]["health_score"],
         "wear_level": d["metrics"]["wear_level"],
         "cycles_to_maintenance": d["maintenance"]["cycles_to_maintenance"],
         "status": d["status"]}
        for mid, d in latest.items()
        if d["maintenance"]["maintenance_urgency"] in ("critical", "high", "medium")
    ]
    result.sort(key=lambda x: order[x["urgency"]])
    return {"count": len(result), "alerts": result}

@app.get("/api/analytics/factory-summary")
def summary():
    if not latest:
        return {"status": "no_data"}
    machines = list(latest.values())
    total   = len(machines)
    running = sum(1 for m in machines if m["status"] == "running")
    temps   = [m["metrics"]["temperature_c"] for m in machines]
    healths = [m["maintenance"]["health_score"] for m in machines]
    wears   = [m["metrics"]["wear_level"] for m in machines]
    uc = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for m in machines:
        uc[m["maintenance"]["maintenance_urgency"]] += 1
    return {
        "total_machines": total, "running": running,
        "faulted": total - running,
        "availability_pct": round(running / total * 100, 1),
        "avg_temperature_c": round(np.mean(temps), 2),
        "max_temperature_c": round(max(temps), 2),
        "avg_health_score": round(np.mean(healths), 1),
        "avg_wear_level": round(np.mean(wears), 4),
        "maintenance_urgency": uc,
        "lines": list({m["line"] for m in machines}),
    }

@app.get("/api/analytics/predictions")
def predictions():
    preds = []
    for mid, d in latest.items():
        wear = d["metrics"]["wear_level"]
        machine = next(m for m in MACHINES if m["id"] == mid)
        cycles_to_crit = max(0, int((0.85 - wear) / machine["wear_rate"])) if wear < 0.85 else 0
        preds.append({
            "machine_id": mid, "machine_name": d["machine_name"],
            "current_wear": round(wear, 4),
            "health_score": d["maintenance"]["health_score"],
            "cycles_to_maintenance": d["maintenance"]["cycles_to_maintenance"],
            "predicted_maintenance_in_hours": round(cycles_to_crit / 1800, 1),
            "predicted_failure_risk_pct": round(min(100, wear * 120), 1),
            "recommendation": (
                "⛔ STOP — maintenance required now" if wear > 0.85 else
                "🔴 Schedule maintenance this shift" if wear > 0.65 else
                "🟡 Monitor closely" if wear > 0.45 else
                "🟢 Operating normally"
            ),
        })
    preds.sort(key=lambda x: x["current_wear"], reverse=True)
    return {"predictions": preds}

# ── Serve frontend ────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def index():
    with open("index.html") as f:
        return f.read()
