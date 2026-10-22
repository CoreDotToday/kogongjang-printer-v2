# -*- coding: utf-8 -*-
"""중앙제어 기록 — 한 폴더에 둔다 (중앙 개편 D1-5).

- 열쇠(job_key)마다 한 기록 (`outbox.Outbox`): 중앙에 보냄(sent · 중앙 번호 · 어느 중앙) · 이 PC 에서 뽑음(local) ·
  들고 있음(waiting, 그림 .bin) · 실패(failed) · 모름(unknown). 예전엔 중앙에 **바로** 보낸 장은 메모리(Once, 10분)에만
  남아, 다시 켠 뒤 같은 열쇠가 오고 링크가 꺼져 있으면 이 PC 에서 또 뽑았다 (중앙도 뽑았으면 두 장).
- 중앙의 지시(명령 id)마다 끝냄 · 실패 · 넘기는 중 · '빼 달라' (`central.Journal`) — 같은 폴더의 commands.json.
  예전엔 설정 옆 central_journal.json 이었다 — 처음 켤 때 옮기고 옛 파일은 .bak 으로 남긴다.

폴더는 설정(exe) 옆 → LOCALAPPDATA\\CoreDotPrinter → 임시 폴더 가운데 처음 쓸 수 있는 곳의 outbox (예전 보낼 줄 폴더 그대로 —
옛 판의 기록을 옮길 것이 없다). 판 내리기(이 판 → 2.10.6)는 보낼 줄이 빈 뒤에 — 옛 판은 commands.json 을 모른다.
"""
import logging
import os
import shutil
import tempfile
import threading

logger = logging.getLogger(__name__)

JOURNAL_NAME = "commands.json"
OLD_JOURNAL_NAME = "central_journal.json"

_lock = threading.Lock()
_folders = {}   # 설정 경로 → 고른 폴더 (한 번 고르면 그대로 — 보낼 줄과 일지가 늘 같은 폴더에)


def _probe_write(folder):
    """정말 쓸 수 있는지 — 폴더가 이미 있는데 쓰기만 막힌 경우(OneDrive 잠금 · 제어된 폴더 액세스)는 만들기 · 읽기는
    되므로 예전엔 그 폴더를 골라 줄에 넣을 때마다 503 이 났다."""
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix="probe.", suffix=".tmp")
    os.close(fd)
    os.remove(tmp)


def _gather(folder, candidates):
    """다른 실행이 다른 후보 폴더에 남긴 장을 이 폴더로 옮긴다 — 실행마다 고르는 폴더가 달라지면(처음엔 막혀
    LOCALAPPDATA, 허용한 뒤엔 exe 옆) 그쪽의 '보낼 차례' 장은 다시 보내지 않아 빠지고, '보냄 · 직접 뽑음' 기록이
    없어져 같은 열쇠를 다시 뽑았다. 그림(.bin)을 먼저, 상태(.json)를 나중에 — 상태만 오고 그림이 없는 장이 없게.
    일지(commands.json)는 이 폴더에 없을 때만 가져온다."""
    here = os.path.normcase(os.path.abspath(folder))
    for other in candidates:
        if os.path.normcase(os.path.abspath(other)) == here or not os.path.isdir(other):
            continue
        try:
            names = os.listdir(other)
        except OSError:
            continue
        for stem in sorted({n[:-5] for n in names if n.endswith(".json") and not n.startswith("item.")
                            and n != JOURNAL_NAME}):
            if os.path.exists(os.path.join(folder, stem + ".json")):
                continue   # 이 폴더에 이미 같은 열쇠 — 이쪽 기록을 둔다
            try:
                for ext in (".bin", ".json"):
                    src = os.path.join(other, stem + ext)
                    if os.path.exists(src):
                        shutil.move(src, os.path.join(folder, stem + ext))
                logger.warning("다른 폴더(%s)에 남아 있던 보낼 줄 기록 %s 을 옮겼습니다", other, stem)
            except OSError as exc:
                logger.warning("다른 폴더(%s)의 보낼 줄 기록 %s 을 옮기지 못했습니다: %s", other, stem, exc)
        journal = os.path.join(other, JOURNAL_NAME)
        if os.path.exists(journal) and not os.path.exists(os.path.join(folder, JOURNAL_NAME)):
            try:
                shutil.move(journal, os.path.join(folder, JOURNAL_NAME))
                logger.warning("다른 폴더(%s)에 남아 있던 지시 일지를 옮겼습니다", other)
            except OSError as exc:
                logger.warning("다른 폴더(%s)의 지시 일지를 옮기지 못했습니다: %s", other, exc)


def candidates(config_path):
    """기록 폴더 후보 — 설정 옆 → LOCALAPPDATA → 임시 폴더."""
    places = [os.path.dirname(config_path)] if isinstance(config_path, str) and config_path else []
    if os.environ.get("LOCALAPPDATA"):
        places.append(os.path.join(os.environ["LOCALAPPDATA"], "CoreDotPrinter"))
    places.append(tempfile.gettempdir())
    return [os.path.join(base, "outbox") for base in places]


def folder_for(config_path):
    """기록 폴더 — 처음 쓸 수 있는 후보. 한 번 고르면 이 실행 동안 그대로 (보낼 줄 · 일지가 같은 폴더)."""
    key = config_path if isinstance(config_path, str) else ""
    with _lock:
        if key in _folders:
            return _folders[key]
        folders = candidates(config_path)
        for i, folder in enumerate(folders):
            try:
                _probe_write(folder)
            except OSError as exc:
                if i == len(folders) - 1:
                    raise
                logger.warning("보낼 줄 폴더를 쓸 수 없습니다 (%s: %s) — 다른 곳에 둡니다", folder, exc)
                continue
            _gather(folder, folders)
            if i == len(folders) - 1 and len(folders) > 1:
                # 임시 폴더 — 윈도우 정리 · 디스크 정리로 지워질 수 있다. 중앙에 못 보낸 손님 카드가 사라진다 (B6)
                logger.warning("중앙으로 보낼 줄을 임시 폴더(%s)에 둡니다 — 이 프로그램 폴더와 LOCALAPPDATA 에 쓸 수 "
                               "없습니다. 윈도우 정리로 지워질 수 있으니 프로그램을 쓸 수 있는 폴더(OneDrive 밖)로 옮기세요",
                               folder)
            elif "onedrive" in folder.lower():
                logger.warning("중앙으로 보낼 줄이 OneDrive 안(%s)에 있습니다 — 동기화가 파일을 잠그면 보낼 줄 쓰기가 "
                               "실패할 수 있습니다. 프로그램을 OneDrive 밖(예: C:\\행사)에 두세요", folder)
            _folders[key] = folder
            return folder
    raise OSError("보낼 줄 폴더를 쓸 수 없습니다")


def journal_path(config_path):
    """지시 일지 — 기록 폴더의 commands.json. 설정 옆의 옛 central_journal.json 이 있으면 처음 한 번 옮기고 .bak 으로 남긴다
    (새 일지가 이미 있으면 옛 것은 .bak 으로만 — 새 것이 더 최근이다). 설정 경로가 없으면(시험의 가짜 설정) None."""
    if not (isinstance(config_path, str) and config_path):
        return None
    try:
        folder = folder_for(config_path)
    except OSError as exc:
        logger.warning("지시 일지 폴더를 쓸 수 없습니다 — 설정 옆에 둡니다 (%s)", exc)
        return os.path.join(os.path.dirname(config_path) or ".", OLD_JOURNAL_NAME)
    new = os.path.join(folder, JOURNAL_NAME)
    old = os.path.join(os.path.dirname(config_path) or ".", OLD_JOURNAL_NAME)
    if os.path.exists(old):
        try:
            if not os.path.exists(new):
                shutil.copy2(old, new)
                logger.warning("지시 일지를 %s 로 옮겼습니다 (옛 파일은 %s.bak)", new, OLD_JOURNAL_NAME)
            os.replace(old, old + ".bak")
        except OSError as exc:
            logger.warning("옛 지시 일지를 옮기지 못했습니다 — 옛 자리를 그대로 씁니다 (%s)", exc)
            return old
    return new


def forget_folders():
    """시험 — 고른 폴더를 잊는다."""
    with _lock:
        _folders.clear()
