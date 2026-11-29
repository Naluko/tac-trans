from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Iterator

_STATE_ACTIVE = 1
_STATE_EXPIRED = 2


@contextmanager
def _com_scope() -> Iterator[None]:
    """Initialize COM on the current worker thread and balance CoUninitialize safely."""
    import comtypes

    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
    except OSError:
        # Thread already initialized COM in another apartment mode; skip CoUninitialize.
        initialized = False
    try:
        yield
    finally:
        if initialized:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _resolve_process_name(pid: int, cache: dict[int, str]) -> str:
    if pid <= 0:
        return "System Sounds"
    if pid in cache:
        return cache[pid]
    name = f"PID {pid}"
    try:
        import psutil

        proc = psutil.Process(pid)
        pname = proc.name()
        if pname:
            name = str(pname)
    except Exception:
        pass
    cache[pid] = name
    return name


def _match_loopback_device(
    endpoint_name: str,
    loopback_devices: list[dict[str, Any]],
) -> dict[str, Any] | None:
    ep_lower = endpoint_name.strip().lower()
    if not ep_lower:
        return None
    for dev in loopback_devices:
        raw_name = str(dev.get("name", "")).strip().lower()
        clean_name = raw_name.removesuffix("[loopback]").strip()
        if clean_name == ep_lower or raw_name == ep_lower:
            return dev
    for dev in loopback_devices:
        raw_name = str(dev.get("name", "")).strip().lower()
        if ep_lower in raw_name:
            return dev
    return None


def get_default_communications_device_name() -> str:
    """Return the Windows default communications playback endpoint FriendlyName, or '' on error."""
    try:
        from pycaw.pycaw import AudioUtilities, EDataFlow, ERole

        with _com_scope():
            dev_enum = AudioUtilities.GetDeviceEnumerator()
            def_comm = dev_enum.GetDefaultAudioEndpoint(
                EDataFlow.eRender.value,
                ERole.eCommunications.value,
            )
            dev = AudioUtilities.CreateDevice(def_comm)
            return str(getattr(dev, "FriendlyName", "") or "")
    except Exception:
        return ""


def probe_audio_endpoints(loopback_devices: list[dict[str, Any]]) -> dict[str, Any]:
    """Probe active Windows WASAPI playback endpoints, live peak meters, and audio sessions."""
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import (
            DEVICE_STATE,
            AudioUtilities,
            EDataFlow,
            ERole,
            IAudioMeterInformation,
            IAudioSessionControl2,
            IAudioSessionManager2,
        )
    except Exception as exc:
        return {"available": False, "error": f"pycaw 不可用: {exc}", "endpoints": []}

    try:
        with _com_scope():
            dev_enum = AudioUtilities.GetDeviceEnumerator()

            def_mm_name = ""
            def_comm_name = ""
            try:
                def_mm = dev_enum.GetDefaultAudioEndpoint(
                    EDataFlow.eRender.value,
                    ERole.eMultimedia.value,
                )
                def_mm_name = str(getattr(AudioUtilities.CreateDevice(def_mm), "FriendlyName", "") or "")
            except Exception:
                pass
            try:
                def_comm = dev_enum.GetDefaultAudioEndpoint(
                    EDataFlow.eRender.value,
                    ERole.eCommunications.value,
                )
                def_comm_name = str(getattr(AudioUtilities.CreateDevice(def_comm), "FriendlyName", "") or "")
            except Exception:
                pass

            collection = dev_enum.EnumAudioEndpoints(
                EDataFlow.eRender.value,
                DEVICE_STATE.ACTIVE.value,
            )
            count = int(collection.GetCount())
            pid_cache: dict[int, str] = {}
            staged: list[dict[str, Any]] = []

            for idx in range(count):
                try:
                    imm = collection.Item(idx)
                    dev = AudioUtilities.CreateDevice(imm)
                    ep_name = str(getattr(dev, "FriendlyName", "") or "").strip()
                    if not ep_name:
                        continue

                    ep_meter = None
                    ep_peak = 0.0
                    try:
                        ep_meter = imm.Activate(
                            IAudioMeterInformation._iid_,
                            CLSCTX_ALL,
                            None,
                        ).QueryInterface(IAudioMeterInformation)
                        ep_peak = float(ep_meter.GetPeakValue() or 0.0)
                    except Exception:
                        ep_meter = None

                    raw_sessions: list[dict[str, Any]] = []
                    try:
                        mgr = imm.Activate(
                            IAudioSessionManager2._iid_,
                            CLSCTX_ALL,
                            None,
                        ).QueryInterface(IAudioSessionManager2)
                        sess_enum = mgr.GetSessionEnumerator()
                        sess_count = int(sess_enum.GetCount())
                        for s_idx in range(sess_count):
                            try:
                                ctl = sess_enum.GetSession(s_idx)
                                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                                state_val = int(ctl2.GetState())
                                if state_val == _STATE_EXPIRED:
                                    continue
                                pid = int(ctl2.GetProcessId())
                                smeter = None
                                speak = 0.0
                                try:
                                    smeter = ctl.QueryInterface(IAudioMeterInformation)
                                    speak = float(smeter.GetPeakValue() or 0.0)
                                except Exception:
                                    smeter = None
                                raw_sessions.append(
                                    {
                                        "pid": pid,
                                        "state_val": state_val,
                                        "meter": smeter,
                                        "peak": speak,
                                    }
                                )
                            except Exception:
                                continue
                    except Exception:
                        pass

                    staged.append(
                        {
                            "name": ep_name,
                            "meter": ep_meter,
                            "peak": ep_peak,
                            "raw_sessions": raw_sessions,
                        }
                    )
                except Exception:
                    continue

            # Second peak sample ~90ms later across all endpoints/sessions in one pass
            # to catch brief speech transients without multiplying wait time per device.
            if staged:
                time.sleep(0.09)
                for item in staged:
                    if item["meter"] is not None:
                        try:
                            p2 = float(item["meter"].GetPeakValue() or 0.0)
                            if p2 > item["peak"]:
                                item["peak"] = p2
                        except Exception:
                            pass
                    for rs in item["raw_sessions"]:
                        if rs["meter"] is not None:
                            try:
                                sp2 = float(rs["meter"].GetPeakValue() or 0.0)
                                if sp2 > rs["peak"]:
                                    rs["peak"] = sp2
                            except Exception:
                                pass

            endpoints: list[dict[str, Any]] = []
            for item in staged:
                ep_name = item["name"]
                merged_by_pid: dict[int, dict[str, Any]] = {}
                for rs in item["raw_sessions"]:
                    pid = rs["pid"]
                    is_active = rs["state_val"] == _STATE_ACTIVE
                    speak = float(rs["peak"])
                    if pid <= 0 and speak < 0.001:
                        continue
                    prev = merged_by_pid.get(pid)
                    if prev is None:
                        merged_by_pid[pid] = {
                            "pid": pid,
                            "process_name": _resolve_process_name(pid, pid_cache),
                            "state": "active" if is_active else "inactive",
                            "peak": round(speak, 4),
                        }
                    else:
                        if is_active:
                            prev["state"] = "active"
                        if speak > prev["peak"]:
                            prev["peak"] = round(speak, 4)

                # Keep active or audible sessions; if none, omit idle background handles
                sessions = [
                    s
                    for s in merged_by_pid.values()
                    if s["state"] == "active" or s["peak"] >= 0.0005
                ]
                sessions.sort(
                    key=lambda s: (s["peak"], 1 if s["state"] == "active" else 0),
                    reverse=True,
                )

                lb = _match_loopback_device(ep_name, loopback_devices)
                is_mm = bool(def_mm_name and ep_name.lower() == def_mm_name.lower())
                is_comm = bool(def_comm_name and ep_name.lower() == def_comm_name.lower())
                ep_peak = round(float(item["peak"]), 4)
                has_audible = ep_peak >= 0.001 or any(s["peak"] >= 0.001 for s in sessions)

                endpoints.append(
                    {
                        "name": ep_name,
                        "loopback_index": lb["index"] if lb else None,
                        "loopback_name": lb["name"] if lb else "",
                        "channels": int(lb["channels"]) if lb else None,
                        "sample_rate": int(lb["sample_rate"]) if lb else None,
                        "is_default_multimedia": is_mm,
                        "is_default_communications": is_comm,
                        "peak": ep_peak,
                        "has_audible": has_audible,
                        "sessions": sessions[:8],
                    }
                )

            endpoints.sort(
                key=lambda e: (
                    1 if e["has_audible"] else 0,
                    e["peak"],
                    len([s for s in e["sessions"] if s["state"] == "active"]),
                    1 if e["is_default_communications"] else 0,
                    1 if e["is_default_multimedia"] else 0,
                ),
                reverse=True,
            )
            return {"available": True, "endpoints": endpoints}
    except Exception as exc:
        return {"available": False, "error": f"音频通道探测失败: {exc}", "endpoints": []}
