"""別プロセスで動く runner コマンド間で、期限まで平文をメモリで保持する。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import select
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(box: Path, job_id: str, deadline: float) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    while token.startswith("-"):  # argparse に独立した --token の値として渡せる形にする。
        token = secrets.token_urlsafe(32)
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), str(box.resolve()), job_id, str(deadline)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", start_new_session=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    threading.Thread(target=process.wait, daemon=True).start()
    with process.stdin, process.stdout:
        process.stdin.write(token + "\n")
        process.stdin.close()
        endpoint = process.stdout.readline().strip()
    if not endpoint:
        raise OSError("依頼トークンの受け渡しを開始できませんでした")
    return digest(token), json.loads(endpoint)


@contextmanager
def fifo(path: Path, flags: int):
    fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise OSError("依頼トークンの受け渡し先が FIFO ではありません")
        yield fd
    finally:
        os.close(fd)


def read_fifo(endpoint: str) -> bytes:
    directory = Path(endpoint)
    reply = directory / secrets.token_hex(16)
    os.mkfifo(reply, 0o600)
    try:
        # 自分でも書き込み側を開いておき、応答前の EOF を避ける。
        with fifo(reply, os.O_RDWR) as response, fifo(directory / "requests", os.O_WRONLY) as requests:
            os.write(requests, reply.name.encode("ascii"))
            if not select.select([response], [], [], 2)[0]:
                raise TimeoutError("依頼トークンの受け渡しが時間切れになりました")
            return os.read(response, 64)
    finally:
        reply.unlink(missing_ok=True)


def read(endpoint: str, token_hash: str) -> str:
    if os.name == "nt":
        try:
            with Client(endpoint, family="AF_PIPE", authkey=bytes.fromhex(token_hash)) as connection:
                if not connection.poll(2):
                    raise TimeoutError("依頼トークンの受け渡しが時間切れになりました")
                raw = connection.recv_bytes(64)
        except AuthenticationError as error:
            raise OSError("依頼トークンの受け渡しを認証できませんでした") from error
    else:
        raw = read_fifo(endpoint)
    token = raw.decode("ascii")
    if digest(token) != token_hash:
        raise ValueError("依頼トークンがメタデータと一致しません")
    return token


def serve_fifo(token: bytes, deadline: float, active) -> None:
    # FIFO に流したバイトは OS のバッファにあり、ファイルの内容として保存されない。
    with tempfile.TemporaryDirectory(prefix="goalie-token-") as folder:
        directory = Path(folder)
        request_path = directory / "requests"
        os.mkfifo(request_path, 0o600)
        with fifo(request_path, os.O_RDWR) as requests:
            print(json.dumps(folder), flush=True)
            while active():
                if not select.select([requests], [], [], max(0, min(1, deadline - time.time())))[0]:
                    continue
                reply = os.read(requests, 32)
                if re.fullmatch(rb"[0-9a-f]{32}", reply) and active():
                    try:
                        with fifo(directory / reply.decode("ascii"), os.O_WRONLY) as response:
                            os.write(response, token)
                    except OSError:
                        continue


def serve_pipe(token: bytes, token_hash: str, deadline: float, active) -> None:
    with Listener(family="AF_PIPE", authkey=bytes.fromhex(token_hash)) as listener:
        def send_token() -> None:
            while active():
                try:
                    with listener.accept() as connection:
                        if active():
                            connection.send_bytes(token)
                except (AuthenticationError, OSError, EOFError):
                    continue

        threading.Thread(target=send_token, daemon=True).start()
        print(json.dumps(listener.address), flush=True)
        while active():
            time.sleep(max(0, min(1, deadline - time.time())))


def serve(box: Path, job_id: str, deadline: float) -> None:
    token = sys.stdin.readline().strip()
    if not token:
        return
    done = box / "done" / f"{job_id}.md"
    withdrawn = box / "tmp" / f"{job_id}.withdrawn.md"

    def active() -> bool:
        return time.time() < deadline and box.is_dir() and not done.exists() and not withdrawn.exists()

    if os.name == "nt":
        serve_pipe(token.encode("ascii"), digest(token), deadline, active)
    else:
        serve_fifo(token.encode("ascii"), deadline, active)


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]))
