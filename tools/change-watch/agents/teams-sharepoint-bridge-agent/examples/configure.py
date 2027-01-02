"""リポジトリから直接動く Teams 専用の DAG を生成する。稼働中の DAG や既存の宛先表は変更しない。"""
import argparse
import json
from pathlib import Path
import sys

import yaml

HERE = Path(__file__).resolve().parent
AGENT = HERE.parent
WATCH = AGENT.parents[1] / "change_watch.py"
GOALIE = AGENT.parents[2] / "goalie/goalie.py"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def write(path, data):
    with path.open("x", encoding="utf-8") as stream:
        yaml.safe_dump(data, stream, allow_unicode=True, sort_keys=False, width=4096)


def configure(hub, sync, output):
    box = hub / ".copilot-jobs"
    targets = box / "targets.json"
    ledger = box / "submitted.json"
    config = output / "change-watch.yaml"
    dags = output / "dags"
    table = json.loads(targets.read_text(encoding="utf-8-sig"))
    fixed = "teams_machines" in table
    if not table.get("teams_machines" if fixed else "targets") or Path(table.get("hub", hub)).resolve() != hub:
        raise ValueError("ハブと、teams_machines または targets を確認してください")
    if hub.is_relative_to(sync) or sync.is_relative_to(hub) or output.is_relative_to(sync):
        raise ValueError("同期フォルダとハブ・生成先を分けてください")
    for name in ("inbox", "outbox"):
        if not (sync / name).is_dir():
            raise ValueError(f"{sync / name} がありません")
    dags.mkdir(parents=True, exist_ok=False)
    if not ledger.exists():
        with ledger.open("x", encoding="utf-8") as stream:
            stream.write("{}")
    watch = load(AGENT / "change-watch.yaml.example")
    watch["state_dir"] = (box / "teams-watch").as_posix()
    watch["sources"]["teams-requests"]["folder"].update(path=(sync / "inbox").as_posix(), settle_sec=10)
    write(config, watch)

    for name, source in [
        ("teams-inbox", AGENT / "change-watch-teams-bridge.yaml.example"),
        ("teams-gc", AGENT / "change-watch-teams-sharepoint-bridge-agent-maintenance.yaml.example"),
        ("teams-results", HERE / "teams-results.yaml.example"),
    ]:
        dag = load(source)
        for step in dag["steps"]:
            command = step["with"]
            command["command"] = Path(sys.executable).as_posix()
            args = command["args"]
            if name == "teams-results":
                args[0] = GOALIE.as_posix()
            else:
                args.insert(0, WATCH.as_posix())
            for option, value in {
                "--config": config, "--plugin": AGENT / "teams_bridge.py", "--inbox": sync / "inbox",
                "--targets": targets, "--log": box / "invalid.jsonl", "--ledger": ledger,
                "--dir": hub, "--outbox": sync / "outbox",
            }.items():
                if option in args:
                    args[args.index(option) + 1] = value.as_posix()
            if fixed and "--plugin" in args:
                args.append("--require-machines")
            if step["name"] == "submit":
                args.extend(["--jobs-py", GOALIE.as_posix()])
        write(dags / f"{name}.yaml", dag)
    return dags


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("hub", "sync", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    arguments = parser.parse_args()
    try:
        print(configure(arguments.hub.resolve(), arguments.sync.resolve(), arguments.output.resolve()))
    except (OSError, ValueError) as error:
        parser.error(str(error))
