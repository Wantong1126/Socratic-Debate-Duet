"""Query one Cyton-compatible receiver; optionally try and verify a channel change.

Close OpenBCI GUI and other serial clients first; power only one acquisition
board and connect one receiver. By default this stops streaming and only queries.
--set-channel N explicitly sends the original Cyton system-channel command once,
then queries the channel again. Silence never counts as a verified change.
This tool does not scan, reset the board, or change EEG settings.

Protocol reference: https://docs.openbci.com/Cyton/CytonSDK/
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import re
import sys
import time


def collect(port, seconds: float, *, end_on_eot: bool = False) -> bytes:
    """Accumulate fragmented replies until $$$ or a bounded deadline."""
    deadline = time.monotonic() + seconds
    data = bytearray()
    while time.monotonic() < deadline:
        data.extend(port.read(min(port.in_waiting or 1, 4096)))
        if end_on_eot and b"$$$" in data:
            break
    return bytes(data)


def report_bytes(label: str, data: bytes, emit) -> None:
    emit(f"{label}: {len(data)} bytes")
    if data:
        emit(f"  RAW: {data!r}")
        emit(f"  HEX: {data.hex(' ')}")
    else:
        emit("  <本次等待窗口内未收到字节>")


def query(port, label: str, command: bytes, seconds: float, emit) -> bytes:
    # Preserve late replies instead of silently discarding input buffers.
    late = collect(port, 0.25)
    if late:
        report_bytes("发送前收到的字节（不归入本次回复）", late, emit)
    emit(f"TX {label}: {command.hex(' ')}")
    port.write(command)
    port.flush()
    response = collect(port, seconds, end_on_eot=True)
    report_bytes(f"RX {label}", response, emit)
    return response


def paired_channel(response: bytes) -> int | None:
    """Read a complete, paired Host/Device reply, never a Host-only override.

    The original protocol appends the channel byte immediately before $$$.
    Accept an ASCII-only number too, but reject conflicting text/binary values.
    """
    values = []
    for frame in response.split(b"$$$")[:-1]:
        match = re.search(
            rb"(?:^|[\r\n])Success: *Host +and +Device +on +Channel(?: +number)? *: *",
            frame,
            re.IGNORECASE,
        )
        if match is None:
            continue
        payload = frame[match.end():]
        if not payload:
            continue
        if 1 <= payload[-1] <= 25:
            number = payload[-1]
            text = payload[:-1].strip()
            if text and (not text.isdigit() or int(text) != number):
                return None
        else:
            text = payload.strip()
            if not text.isdigit():
                continue
            number = int(text)
        if 1 <= number <= 25:
            values.append(number)
    # Multiple conflicting replies may be delayed/stale; do not pick one.
    return values[0] if values and len(set(values)) == 1 else None


def change_and_verify(port, requested: int, seconds: float, emit) -> bool:
    if not 1 <= requested <= 25:
        raise ValueError("channel must be in 1..25")
    query(port, f"尝试同时更改板子和接收器到频道 {requested}", bytes([0xF0, 0x01, requested]), seconds, emit)
    response = query(port, "修改后重新读取频道", b"\xf0\x00", seconds, emit)
    actual = paired_channel(response)
    if actual == requested:
        emit(f"VERIFIED：接收器已报告板子和接收器同在无线频道 {actual}。")
        emit("这确认当前频道；断电保存需重启板子和接收器后，再用不带 --set-channel 的命令检查。")
        return True
    if actual is not None:
        emit(f"NOT VERIFIED：读回频道 {actual}，与目标 {requested} 不同。")
    else:
        emit("NOT VERIFIED：没有收到能确认板子和接收器频道的读回，本次更改未确认。")
    emit("正常出数据不能单独证明频道已更改。请保留以上 RAW 回复。")
    return False


def summarize(channel: bytes, status: bytes, registers: bytes) -> str:
    """Require recognizable protocol replies before assigning a radio state."""
    status_text = b" ".join(status.lower().split())
    channel_text = b" ".join(channel.lower().split())
    actual = paired_channel(channel)
    if actual is not None:
        return f"接收器报告板子和接收器同在无线频道 {actual}。"
    if b"success:" in status_text and b"system is up" in status_text:
        return "收到 System is up：接收器报告当前与板子的无线通信正常。"
    if b"failure:" in status_text and (
        b"system is down" in status_text
        or b"communications timeout" in status_text
    ):
        return (
            "收到明确的无线失败回复：接收器支持该查询，但当前无线链路未建立。"
            "下一步才是核对单板供电、配对和频道。"
        )
    if b"channel" in channel_text and (
        b"success:" in channel_text or b"failure:" in channel_text
    ):
        return "频道查询有明确回复；状态查询未确认成功，请保留上面的原始回复。"
    if b"ads1299" in registers.lower() or b"ads_id" in registers.lower():
        return (
            "寄存器查询收到 ADS 信息，但未确认无线配置协议。"
            "数据命令可用不代表兼容板支持原版 Cyton 的频道配置指令。"
        )
    if channel or status or registers:
        return "收到字节，但尚未确认标准无线配置回复；请依据 RAW/HEX 继续判断。"
    return (
        "串口已打开，但三项查询均未收到字节。"
        "目前不能区分接收器型号/固件、串口参数和无线链路问题，也不能据此判定板子损坏。"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="仅列出串口")
    parser.add_argument("--port", help="明确指定 USB 接收器端口，例如 COM7")
    parser.add_argument("--set-channel", type=int, choices=range(1, 26), metavar="1..25", help="尝试原版系统改频道指令，并重新读回验证；操作时只开一套设备")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--timeout", type=float, default=4.0, help="每项查询最多等待的秒数")
    parser.add_argument("--log", type=Path, help="日志路径；默认保存到 reports/dev/cyton_radio/")
    args = parser.parse_args(argv)
    if args.set_channel is not None and (not args.port or args.list):
        parser.error("--set-channel 必须与 --port 一起使用，不能与 --list 一起使用")
    if args.baud <= 0 or not 1 <= args.timeout <= 30:
        parser.error("baud 必须为正数，timeout 必须在 1–30 秒之间")

    try:
        import serial
        from serial.tools.list_ports import comports
    except ImportError:
        print("缺少 pyserial。请运行：python -m pip install pyserial")
        return 2

    ports = sorted(comports(), key=lambda item: item.device)
    print("当前串口（拔掉/插回接收器，比较哪一项消失/出现）：")
    for item in ports:
        print(f"  {item.device}: {item.description} | {item.hwid}")
    if not ports:
        print("  未枚举到串口")
    if args.list or not args.port:
        if not args.list:
            print("请确认 USB 接收器端口后，运行：python scripts/cyton_radio_diagnostic.py --port COM号")
        return 0

    selected = next((item for item in ports if item.device.casefold() == args.port.casefold()), None)
    if selected is None:
        print(f"未找到 {args.port}，没有尝试连接。请重新确认 USB 接收器对应的端口。")
        return 2
    if "BTHENUM" in selected.hwid.upper():
        print("所选端口是蓝牙虚拟串口；请重新选择独立 USB 接收器的端口。")
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = args.log or Path(__file__).resolve().parents[1] / "reports" / "dev" / "cyton_radio" / f"diagnostic_{stamp}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        def emit(message):
            print(message, flush=True)
            log.write(message + "\n")
            log.flush()

        emit(f"时间：{datetime.now().astimezone().isoformat()}")
        emit(f"Python：{sys.executable}；pyserial：{serial.__version__}")
        emit(f"端口：{selected.device}；{selected.description}；{selected.hwid}；baud={args.baud}")
        emit("测试条件：关闭 GUI/其他串口程序，只开一块采集板、只插一个接收器。")
        if args.set_channel is None:
            emit("操作：停止数据流并查询；不会扫描或修改无线频道。")
        else:
            emit(f"操作：先查询，再尝试原版指令设置频道 {args.set_channel} 并读回验证；不会扫描。")
        try:
            with serial.Serial(selected.device, args.baud, timeout=0.05, write_timeout=2) as port:
                report_bytes("打开后收到的字节", collect(port, 1.0), emit)
                emit("TX 停止数据流：73（ASCII s）")
                port.write(b"s")
                port.flush()
                report_bytes("停止后收到的字节", collect(port, 0.75), emit)
                channel = query(port, "读取频道", b"\xf0\x00", args.timeout, emit)
                status = query(port, "查询无线状态", b"\xf0\x07", args.timeout, emit)
                registers = query(port, "读取采集板寄存器", b"?", args.timeout, emit)
                trailing = collect(port, 0.25)
                if trailing:
                    report_bytes("最后收到的延迟字节", trailing, emit)
                emit("判断：" + summarize(channel, status, registers))
                if args.set_channel is not None:
                    actual = paired_channel(channel)
                    if actual == args.set_channel:
                        emit(f"VERIFIED：修改前已读回目标频道 {actual}，没有发送更改指令。")
                        return 0
                    board_replied = (
                        actual is not None
                        or b"system is up" in status.lower()
                        or b"ads1299" in registers.lower()
                        or b"ads_id" in registers.lower()
                    )
                    if not board_replied:
                        emit("NOT VERIFIED：未确认采集板能通信，没有发送更改频道指令。")
                        return 3
                    return 0 if change_and_verify(port, args.set_channel, args.timeout, emit) else 3
        except serial.SerialException as exc:
            emit(f"串口错误：{exc!r}")
            emit("若为拒绝访问：先退出占用该端口的 GUI/Python/串口监视器，再重试。")
            return 2
        finally:
            emit(f"日志：{log_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
