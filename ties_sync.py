"""TIES local camera sync. No sensors, networking, playback or modifications to source media."""
import argparse
import json
import math
import wave
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np

RATE = 8000
HOP = 80
OUT = 48000
TICK = HOP / RATE


def ffmpeg_exe():
    binary = shutil.which('ffmpeg')
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise ValueError('项目环境缺少 imageio-ffmpeg')


def decode(src, track, filters, out):
    if track < 1:
        raise ValueError('音轨编号从 1 开始。')
    cmd = [ffmpeg_exe(), '-nostdin', '-hide_banner', '-loglevel', 'error', '-n',
           '-protocol_whitelist', 'file', '-i', str(src), '-map', f'0:a:{track-1}',
           '-map_metadata', '-1', '-vn', '-sn', '-dn', '-af', filters] + out
    job = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if job.returncode:
        msg = job.stderr.decode('utf8', 'replace').strip()[-1000:]
        raise ValueError(f'无法处理 {src.name} 的第 {track} 条音轨。确认轨道存在，文件可读取。\n{msg}')
    return job.stdout


def reference(src, track):
    # Retain initial silence and fill timestamp gaps relative to the container origin.
    return np.frombuffer(decode(src, track, f'aresample={RATE}:async=1:first_pts=0',
                                ['-ac', '1', '-f', 'f32le', 'pipe:1']), dtype='<f4')


def features(x):
    """Robust multi-band speech envelopes at 100 Hz. Reject steady bus noise."""
    if len(x) < RATE * 12:
        raise ValueError('自动模式需要至少 12 秒的录音。建议先试录 60 秒，持续说话。')
    if not np.isfinite(x).all() or np.max(np.abs(x)) < 1e-5:
        raise ValueError('参考轨无有效声音。请检查手机原声和电脑麦克风轨。')
    win = np.hanning(256).astype('f')
    edges = [9, 16, 24, 35, 49, 67, 89, 116]
    frames = np.lib.stride_tricks.sliding_window_view(x, len(win))[::HOP]
    f = np.empty((len(frames), len(edges)-1), dtype='f')
    for j in range(0, len(f), 4096):
        spec = np.abs(np.fft.rfft(frames[j:j+4096] * win, axis=1)) ** 2
        f[j:j+len(spec)] = np.log(1e-9 + np.add.reduceat(spec[:, :edges[-1]], edges[:-1], axis=1))
    # Remove the local mean (0.51 s) and suppress quiet parts of the recording.
    a = np.pad(f, ((26,25),(0,0)), mode='edge').cumsum(axis=0, dtype='d')
    f -= ((a[51:]-a[:-51]) / 51).astype('f')
    f /= np.maximum(f.std(axis=0), 0.15)
    f = np.clip(f, -4, 4)
    f /= np.maximum(1., np.sqrt(np.mean(f*f, axis=1, keepdims=True)))
    return np.ascontiguousarray(f.T)


def candidates(phone, pc):
    """Search the entire phone recording independently for each computer excerpt."""
    shortest = min(phone.shape[1], pc.shape[1])
    size = min(1000, shortest//5)
    length = phone.shape[1] - size + 1
    nfft = 1 << (phone.shape[1]+size-2).bit_length()
    fft = np.fft.rfft(phone, nfft, axis=1)
    power = np.r_[0., np.cumsum(np.sum(phone**2, axis=0), dtype='d')]
    norm = np.maximum(power[size:]-power[:-size], size*0.10)
    n = min(47, max(5, int(pc.shape[1] / size)))
    found = []
    for start in np.linspace(0, pc.shape[1]-size, n, dtype=int):
        w = pc[:, start:start+size]
        energy = float(np.sum(w*w))
        if energy < 0.10*size:
            continue
        kernel = np.fft.rfft(w, nfft, axis=1).conj()
        corr = np.fft.irfft(np.sum(fft * kernel, axis=0), nfft)[:length]
        corr /= np.sqrt(norm*energy)
        j = int(np.argmax(corr))
        peak = float(corr[j])
        # Quadratic interpolation of an envelope correlation peak.
        frac = 0.
        if 0 < j < len(corr)-1:
            v, mid, z = corr[j-1:j+2]
            frac = float(np.clip(.5*(v-z)/(v-2*mid+z-1e-12), -.5, .5))
        corr[max(0,j-40):j+41] = -1.
        alt = float(corr.max())
        if peak < .18 or peak < alt+.045 or peak < alt*1.20:
            continue
        found.append([(start+size*.5)*TICK, (j+frac+size*.5)*TICK, peak])
    return np.asarray(found, dtype=float).reshape(-1, 3), size*TICK


def align(phone, pc):
    matches, chunk = candidates(features(phone), features(pc))
    if len(matches) < 4:
        raise ValueError('共同声音不足或重复。确认电脑参考轨是麦克风、手机保留原声，并检查是否剪辑过。')
    x, y, weights = matches.T
    best, score = None, -1
    for i in range(len(x)-1):
        for j in range(i+1, len(x)):
            m = (y[j]-y[i])/(x[j]-x[i])
            if abs(m-1) > .002:
                continue
            good = np.abs(y-y[i]-m*(x-x[i])) <= .025
            value = np.sum(weights[good])
            if value > score:
                best, score = good, value
    if best is None or sum(best) < 4:
        raise ValueError('音轨时间关系不稳定。请检查是否暂停或剪切过，按连续片段同步。')
    for _ in range(3):
        if sum(best) < 4:
            raise ValueError('可靠的时间点不足。请检查原片。')
        m, b = np.polyfit(x[best], y[best], 1, w=weights[best])
        residual = np.abs(y-(m*x+b))
        best = residual <= .025
    # Reject pauses, repeated takes, weak overlap, and false matches.
    if sum(best) < max(4, .8*len(matches)) or abs(m-1) > .002:
        raise ValueError('检测到时间跳变或偏差过大。这条素材不适合一次线性校正。')
    t1, t2 = max(0.,-b/m), min(len(pc)/RATE, (len(phone)/RATE-b)/m)
    if t2-t1 < 11 or np.ptp(x[best]) < (t2-t1)*.55:
        raise ValueError('有效匹配集中在一小段。请检查开头和结尾的共同声音。')
    if (x[best].min()-t1 > max(chunk, .28*(t2-t1)) or
        t2-x[best].max() > max(chunk, .28*(t2-t1))):
        raise ValueError('开头或结尾缺少匹配。请增加两端的谈话。')
    if np.max(np.diff(x[best])) > max(chunk*2.5, .48*(t2-t1)):
        raise ValueError('中间有很长一段无法核对，请分段同步。')
    # Hold out each third in turn. Do not evaluate only the fitted points.
    checks = {}
    for index, label in enumerate(('start', 'middle', 'end')):
        region = (x >= t1+(t2-t1)*index/3) & (x < t1+(t2-t1)*(index+1)/3)
        train, test = best & ~region, best & region
        if test.sum() == 0 or train.sum() < 2:
            raise ValueError('首、中、尾缺少独立匹配。')
        slope, intercept = np.polyfit(x[train], y[train], 1, w=weights[train])
        errors = np.abs(y[test]-(slope*x[test]+intercept))*1000
        checks[label] = dict(windows=int(test.sum()), max_error_ms=round(float(errors.max()), 3),
                             median_correlation=round(float(np.median(weights[test])), 4))
        if errors.max() > 35:
            raise ValueError('分段交叉验证误差超过 35 毫秒，停止自动对齐。')
    details = {'cross_validation': checks, 'inlier_fraction': float(best.mean()),
               'median_correlation': float(np.median(weights[best])), 'mode':'audio', 'accepted':int(sum(best)), 'candidates':len(matches),
               'max_fit_error_ms':round(float(residual[best].max())*1000,2),
               'matched_pc_range_s':[round(float(v),3) for v in (x[best].min(),x[best].max())],
               'matches_pc_phone_s':[[round(float(u),4),round(float(v),4)] for u,v in matches[best,:2]]}
    return float(m), float(b), details


def render(src, track, dest, m, b, seconds):
    # Resample once at a virtual 10x timebase to keep rounding under ~2 ms/30 min.
    virtual = 10*OUT
    count = round(OUT*seconds)
    shift = round(OUT*b)
    chain = [f'aresample={OUT}:async=1:first_pts=0','aformat=channel_layouts=stereo',
             f'asetrate={virtual}', f'aresample={round(virtual*m)}', f'asetrate={OUT}', 'asetpts=N/SR/TB']
    if shift < 0:
        chain.extend([f'atrim=start_sample={-shift}', 'asetpts=N/SR/TB'])
    elif shift > 0:
        chain.append(f'adelay={shift}S:all=1')
    chain.extend([f'apad=whole_len={count}', f'atrim=end_sample={count}'])
    decode(src, track, ','.join(chain), ['-ar', str(OUT), '-ac', '2', '-c:a','pcm_s24le', str(dest)])
    if abs(dest.stat().st_size-6*count) > 8192:
        raise ValueError('导出长度与参考音轨不一致。请检查源文件。')
    # Verify content in the *rendered* section, excluding WAV metadata.
    peak = 0
    with dest.open('rb') as f:
        head = f.read(4096)
        data = head.find(b'data')
        if data < 0:
            raise ValueError('未能读取 WAV 文件头。')
        f.seek(data+8)
        while buf := f.read(3*262144):
            a = np.frombuffer(buf, dtype='u1')
            if len(a) < 3:
                break
            top = (a[2::3].view('i1').astype('i4') << 8) + a[1:len(a)//3*3:3]
            peak = max(peak, int(np.abs(top).max()))
    if peak < 4:
        raise ValueError('对齐后的音乐几乎全静音。检查 音乐轨和实际音频设备。')
    return round(20*math.log10(peak / 32768),1)


def mov_duration(path):
    """Movie presentation duration, including edits. Skip video payload."""
    with path.open('rb') as f:
        end = path.stat().st_size
        while f.tell()+8 <= end:
            start = f.tell()
            size = int.from_bytes(f.read(4), 'big')
            name = f.read(4)
            if size == 1:
                size = int.from_bytes(f.read(8), 'big')
            if size < f.tell()-start or start+size > end:
                break
            if name == b'moov':
                end = start+size
                continue
            if name == b'mvhd':
                version = f.read(1)
                width = 8 if version == b'\x01' else 4
                f.seek(3+width*2, 1)
                scale = int.from_bytes(f.read(4), 'big')
                duration = int.from_bytes(f.read(width), 'big')
                if scale and 0 < duration/scale < 24*3600:
                    return duration/scale
                break
            f.seek(start+size)
    raise ValueError('无法读取原片 MOV 时间轴。')


def preview(phone, music, dest):
    cmd = [ffmpeg_exe(), '-nostdin', '-hide_banner', '-loglevel', 'error', '-n',
           '-protocol_whitelist', 'file', '-i', str(phone), '-i', str(music),
           '-filter_complex',
           '[0:a:0]aresample=48000:async=1:first_pts=0,aformat=channel_layouts=stereo[voice];'
           '[voice][1:a]amix=inputs=2:duration=longest:weights=1 0.7:normalize=0,'
           'alimiter=limit=0.96:latency=1[mix]',
           '-map', '0:v:0', '-map', '[mix]', '-map_metadata', '-1', '-c:v', 'copy',
           '-c:a', 'aac', '-b:a', '256k', str(dest)]
    result = subprocess.run(cmd, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf8', 'replace')[-1000:])


def sync(phone, session):
    phone, session = phone.resolve(), session.resolve()
    mic, music = session/'conversation.wav', session/'music.wav'
    if not phone.is_file() or not session.is_dir():
        raise ValueError('请选择本地 iPhone 视频和本场录音目录。')
    out = session/'sync'
    index = 1
    while out.exists():
        index += 1
        out = session/f'sync_{index}'
    out.mkdir()
    report = out/'sync_report.json'
    info = {}
    print(f'本机同步输出 {out}', flush=True)
    try:
        with wave.open(str(mic)) as a, wave.open(str(music)) as b:
            if (a.getframerate() != OUT or b.getframerate() != OUT or
                    a.getnframes() != b.getnframes() or a.getnchannels() != 1 or b.getnchannels() != 2):
                raise ValueError('需要同长的 48 kHz 单声道谈话与立体声音乐。')
        seconds = mov_duration(phone)
        m, b, info = align(reference(phone, 1), reference(mic, 1))
        info.update(movie_seconds=seconds, offset_seconds=b, drift_ppm=(m-1)*1e6,
                    phone_seconds_per_pc_second=m, confidence='passed',
                    transform='phone_seconds = offset_seconds + phone_seconds_per_pc_second * pc_seconds')
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            aligned = Path(tmp)/'music_aligned.wav'
            mp4 = Path(tmp)/'preview.mp4'
            info['music_peak_dbfs'] = render(music, 1, aligned, m, b, seconds)
            preview(phone, aligned, mp4)
            aligned.rename(out/aligned.name)
            mp4.rename(out/mp4.name)
        info['status'] = 'complete'
    except Exception as exc:
        info.update(status='failed', reason=str(exc))
        info.setdefault('confidence', 'insufficient')
        raise
    finally:
        report.write_text(json.dumps(info, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf8')
    return out


def main():
    p = argparse.ArgumentParser(description='通过谈话将本场音乐对齐到 iPhone MOV')
    p.add_argument('phone', type=Path, nargs='?')
    p.add_argument('session', type=Path, nargs='?')
    args = p.parse_args()
    if not args.phone or not args.session:
        import tkinter as tk
        from tkinter.filedialog import askopenfilename, askdirectory
        root = tk.Tk()
        root.withdraw()
        phone = args.phone or askopenfilename(title='选择 iPhone 原片')
        if not phone:
            return
        folder = args.session or askdirectory(title='选择本场录音文件夹', initialdir=str(Path(__file__).resolve().parent/'recordings/duet'))
        if not folder:
            return
        args.phone, args.session = Path(phone), Path(folder)
        root.destroy()
    sync(args.phone, args.session)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, ImportError, wave.Error) as exc:
        sys.exit(f'停止。{exc}')
