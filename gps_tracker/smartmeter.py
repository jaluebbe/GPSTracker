#!venv/bin/python3
import argparse
import json
import logging
import os
import time
import urllib.request

import redis

CHANNEL = "smart_meter"
CONFIG_PATH = "/home/gpstracker/gps_config.json"
PHASES = ("L1", "L2", "L3")


def _get_json(url, timeout=1.1):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def _read_gen1(host):
    """Shelly 3EM (generation 1)."""
    status = _get_json(f"http://{host}/status")
    phases = {}
    for name, emeter in zip(PHASES, status["emeters"]):
        if not emeter["is_valid"]:
            return None
        phases[name] = {
            "power": emeter["power"],
            "current": emeter["current"],
            "voltage": emeter["voltage"],
        }
    return {"power": status["total_power"], **phases}


def _read_gen2_3em(host):
    """Shelly Pro 3EM (generation 2)."""
    status = _get_json(f"http://{host}/rpc/EM.GetStatus?id=0")
    phases = {
        name: {
            "power": status[f"{prefix}_act_power"],
            "current": status[f"{prefix}_current"],
            "voltage": status[f"{prefix}_voltage"],
        }
        for name, prefix in zip(PHASES, "abc")
    }
    return {"power": status["total_act_power"], **phases}


READERS = {"1": _read_gen1, "2_3em": _read_gen2_3em}


def build_report(reading):
    data = {
        "utc": time.time(),
        "type": "smart_meter",
        "power": max(reading["power"], 0),
        "powerProduction": -min(reading["power"], 0),
    }
    for index, name in enumerate(PHASES, start=1):
        data[f"power{name}"] = reading[name]["power"]
        data[f"current{name}"] = reading[name]["current"]
        data[f"voltagePhase{index}"] = reading[name]["voltage"]
    return data


def main():
    parser = argparse.ArgumentParser(description="Shelly 3EM to Redis")
    parser.add_argument("host", nargs="?", help="address of the Shelly device")
    parser.add_argument("--generation", choices=READERS)
    parser.add_argument("--interval", type=float)
    parser.add_argument("--config", default=CONFIG_PATH)
    args = parser.parse_args()
    config = {}
    if os.path.exists(args.config):
        with open(args.config) as config_file:
            config = json.load(config_file).get("smartmeter", {})
    host = args.host or config.get("host")
    if host is None:
        parser.error(f"no host given and none found in {args.config}")
    generation = args.generation or str(config.get("generation", "1"))
    interval = args.interval or config.get("interval", 1.0)
    logging.basicConfig(level=logging.INFO)
    read = READERS[generation]
    redis_connection = redis.Redis()
    available = True
    while True:
        t_start = time.time()
        try:
            reading = read(host)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            reading = None
            error = repr(exc)
        else:
            error = "invalid reading"
        if reading is None:
            if available:
                logging.warning("%s: %s", host, error)
                available = False
        else:
            available = True
            report = json.dumps(build_report(reading))
            redis_connection.lpush(CHANNEL, report)
            redis_connection.ltrim(CHANNEL, 0, 30)
            redis_connection.publish(CHANNEL, report)
        time.sleep(max(0, interval - (time.time() - t_start)))


if __name__ == "__main__":
    main()
