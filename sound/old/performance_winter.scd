// Winter 演奏引擎。实时 OSC 与离线乐谱共用此文件。直接试听请运行同目录 winter_demo.scd。
// A/B 后缀表示交替写入的两组音高缓存，与演奏者 A/B 无关。
// 写入顺序：先写频率和权重，最后在同一 OSC bundle 切换 voicingBank / 触发 noteTrigger。

~winterPartials = Array.fill(6, { |i| (i+1) ** -1.65 });

~winterBrightness = {
    var groups = Lag.kr(\musicGroups.kr([1,1,1,1]), 0.35);
    var shade = (groups[1] / groups[0].max(0.18)).clip(1, 5.6);
    var association = \associationBrightness.kr(0);
    var continuous = \continuousBrightness.ir(0);
    var brightness = Select.kr(continuous, [
        ((shade-1) / ((1/0.18)-1)).clip(0,1) * association,
        Lag.kr(\alphaBrightness.kr(0.5).clip(0,1), 0.45)
    ]);
    [brightness, Select.kr(association.max(continuous), [shade.sqrt, 1])]
};

~winterWeights = { |brightness, woodwind|
    var tilt = \previewHarmonicTilt.ir(0);
    var base = ~winterPartials;
    var bright = [0.65, 0.56, 0.42, 0.30, 0.25, 0.19].collect({ |w, i| w * ((i+1) ** tilt) });
    var weights;
    // Only the synthetic B defines this optional timbre.
    if(woodwind.notNil) {
        base = Select.kr(woodwind, [base, [1, 0.12, 0.32, 0.045, 0.09, 0.02]]);
        bright = Select.kr(woodwind, [bright, [0.67, 0.41, 0.80, 0.13, 0.31, 0.08]]);
    };
    weights = base + ((bright-base) * brightness);
    weights * (base.squared.sum / weights.squared.sum).sqrt
};

~winterFrequencies = { |bank|
    Select.kr(bank, [\voiceFrequenciesA.kr(65.41!6), \voiceFrequenciesB.kr(65.41!6)])
};

// 每个和弦音内六个分音各自缓慢漂移。各音也错开相位和速率，同一音位的尾音槽共用这组 LFO。
~winterDrift = { |lane, amount|
    Array.fill(6, { |i|
        var rate = 0.019 + (i * 0.0067) + (lane * 0.0013);
        var phase = ((lane*1.91) + (i*2.39)) % 2pi;
        var cents = SinOsc.kr(rate, phase, (3+i) * amount);
        2 ** (cents / 1200)
    })
};

~winterTone = { |frequency, partials, ratios|
    var f = frequency.clip(40,1400);
    Mix(Array.fill(6, { |i| SinOsc.ar(f * (i+1) * ratios[i], 0, partials[i]) }))
};

~winterBowedVibraphoneTone = { |frequency, target, brightness, ratio, phaseTap, reset=0, from=0|
    // 按目标音锁定采样。滑音只调播放速度，经过相邻采样的分界时也能连贯。
    var boundaries = Array.fill(~winterSampleRoots.size-1, { |i|
        (~winterSampleRoots[i] * ~winterSampleRoots[i+1]).sqrt
    });
    var index = Mix(boundaries.collect({ |threshold| target > threshold }));
    var buf = Select.kr(index, ~winterSampleBuffers);
    var rate = frequency.clip(40,1400) / Select.kr(index, ~winterSampleRoots) * BufRateScale.kr(buf) * ratio;
    var position = Phasor.ar(reset, rate, 0, BufFrames.kr(buf), from);
    var recorded = BufRd.ar(1, buf, position, 1, 4);
    var soft = LPF.ar(recorded, ((frequency*4)+650).clip(900,6000));
    if(phaseTap.notNil) { phaseTap.(position) };
    soft + ((recorded-soft) * brightness)
};

~winterFilter = { |tone, cutoff|
    RLPF.ar(tone, cutoff.clip(500,7500), \resonanceQ.kr(1.1).clip(0.7,2).reciprocal)
};

// 每层只有一套延迟反馈和一台混响，所有旧音共享其尾音。
// dry 同时直达混音和混响发送；echo 同时进入两路，delayMix=0 时两路均无回声。
~winterRoom = { |dry, delayTimes, echoLP, roomLP, sendExtra=0, returnLevel=1|
    var feedback = LocalIn.ar(2);
    var echo = DelayC.ar(dry + (feedback.reverse * 0.35), 0.7, delayTimes);
    var direct, wet;
    echo = LPF.ar(HPF.ar(echo, \delayHighpassHz.kr(180).clip(40,1000)), echoLP)
        * Lag.kr(\delayMix.kr(1).clip(0,1), 0.03);
    LocalOut.ar(echo);
    echo = echo * 0.32;
    wet = GVerb.ar((dry + echo + sendExtra).sum * 0.5, 60, \reverbTime.kr(9).clip(0.2,30),
        0.65, 0.5, 30, 0, 0.12, 0.65, 80);
    wet = LPF.ar(HPF.ar(wet, \reverbHighpassHz.kr(150).clip(40,1000)), roomLP) * returnLevel;
    direct = dry + (echo * returnLevel);
    [direct, wet]
};

~winterOutput = { |signal, heldMix=0|
    var alive = LagUD.kr(\transportAlive.kr(1), 0.15, 0.5);
    var unmuted = LagUD.kr(1 - \sensorMuted.kr(0), 0.15, 0.5);
    var level = LeakDC.ar(signal) * \outputTrim.kr(0.42) * alive * unmuted.max(heldMix);
    Out.ar(\out.kr(0), Limiter.ar(level, \rolePeakLimit.kr(0.7)))
};

~winterRoomMix = { |dry, wet|
    XFade2.ar(dry, wet, Lag.kr(\reverbMix.kr(0.4).clip(0,1), 0.03) * 2 - 1)
};

// Each performance node owns its deadline. TDelay ignores further requests
// until the first 15 seconds have elapsed, including already bundled events.
~winterChallenge = { |strike, gate|
    var request = \challenge.tr(0);
    var ready = (PulseCount.kr(strike) > 0) * gate;
    var valid = request * ready;
    var active = SetResetFF.kr(valid, TDelay.kr(valid, 15) + (gate <= 0)) * gate;
    var edge = HPZ1.kr(active);
    (request: request, ready: ready, active: active, start: edge > 0,
        resume: (edge < 0) * gate, blend: VarLag.kr(active, 0.16, warp: \sine),
        normal: 1 - VarLag.kr(Gate.kr(active, gate), 0.16, warp: \sine))
};

~winterStrongest = { |values|
    var best = values[0], index = 0;
    values.drop(1).do { |v,i|
        index = Select.kr(v > best, [index, i+1]);
        best = best.max(v);
    };
    index
};

~winterChallengeReply = { |state, frequency|
    var pitch = Latch.kr(frequency, state[\start]);
    var status = state[\ready] * (2 - state[\start]); // 0 waiting, 1 accepted, 2 already held
    var remaining = (15 - Sweep.kr(state[\start])).max(0) * state[\active];
    SendReply.kr(state[\request], '/winter/challenge', [\challengePort.kr(0), status, pitch, remaining]);
    Poll.kr(state[\start], pitch, "WINTER_HELD_HZ");
    Poll.kr(state[\resume], Timer.kr(state[\start] + state[\resume]), "WINTER_RESUME_AFTER_S");
};

// Rank a pressed key above a release, a release above a rest, then by strike order.
~winterNotePriority = { |count, hit, down, env|
    Latch.kr(count, hit) + ((count+1) * ((env > 0.001) + (2*down)))
};

// Layer A — 一个槽是一整个和弦。起音时锁定音高、音量和力度；换区时两槽同时淡入淡出。
~winterGround = { |name, blinkEnabled=false|
    SynthDef(name, {
        var gate = \gate.kr(1), bank = \voicingBank.kr(0);
        var freqs = ~winterFrequencies.(bank);
        var gains = Select.kr(bank, [\voiceWeightsA.kr([1,1,1,1,0,0]), \voiceWeightsB.kr([1,1,1,1,0,0])]);
        // Lower middle of the populated pitches (also handles unsorted chords).
        var occupied = gains > 0, middle = (occupied.sum - 1).max(0).div(2);
        var middleLane = freqs.collect { |f,i|
            ((((freqs < f) * occupied).sum - middle).abs < 0.5) * occupied[i] * i
        }.sum;
        var color = ~winterBrightness.(), partials = ~winterWeights.(color[0]);
        var cutoff = \cutoffHz.kr(1800) * color[1];
        var ratios = Array.fill(6, { |n| ~winterDrift.(n, \driftAmount.kr(1).clip(0,1)) });
        // 中心 2449 Hz，半功率带宽约 1500–4000 Hz。音量在下方由力度和包络继续衰减。
        var breath = BPF.ar(PinkNoise.ar, 2449, 1.02) * \breathLevel.kr(0.075).clip(0,0.15);
        var trigger = (Changed.kr(bank) + Impulse.kr(0)) * \chordEnabled.kr(1) * gate;
        var morph = \voicingCrossfade.kr(1.3).max(0.008);
        var step = 0, lowest = 0, epoch, roomLevel = 1, count, current, attack, release;
        var voices, raw, lift, tape, room, signal, eq, challenge, selected, held, heldHz, resumeEpoch;
        if(blinkEnabled) {
            step = \driftStep.tr(0) * gate;
            lowest = \driftLowest.tr(0) * step;
            epoch = PulseCount.kr(step);
            trigger = trigger.max(step);
            roomLevel = Ramp.kr(1 - (0.7 * \driftFocus.kr(0)), 0.025);
        };
        challenge = ~winterChallenge.(trigger, gate);
        // Keep the sounding slot intact. On release read today's bank once.
        trigger = (trigger * (1 - challenge[\active] + challenge[\start])).max(challenge[\resume]);
        count = PulseCount.kr(trigger);
        current = (count-1) % 6;
        attack = Select.kr(count > 1, [\chordAttack.kr(2.5), morph]);
        release = Select.kr(gate > 0, [\chordRelease.kr(6), morph]);
        if(blinkEnabled) {
            attack = Select.kr(step, [attack, \driftAttack.kr(0.02)]);
            release = Select.kr(step, [release, \chordRelease.kr(6)]);
        };
        resumeEpoch = PulseCount.kr(challenge[\resume]);
        attack = Select.kr(challenge[\resume], [attack, 0.16]);
        voices = Array.fill(6, { |slot|
            var active = (current-slot).abs < 0.5, hit = trigger * active;
            var pitches = Latch.kr(freqs, hit), weights = Latch.kr(gains, hit);
            var strength = Latch.kr(\strikeStrength.kr(1).clip(0,1), hit);
            var gain = \chordSlotGain.kr(1).clip(0,1) * Select.kr(\normalizeChord.ir(0),
                [1, 2 / weights.squared.sum.max(1).sqrt]);
            var env = EnvGen.kr(Env.adsr(Latch.kr(attack, hit), 2, 0.9, release, curve: \sine),
                active * gate * (count > 0));
            var contour = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            var handoff = 1, tone, panned, tones, lane = Latch.kr(middleLane, hit);
            // A's channel chords have four to six notes in every playback mode.
            tones = Array.fill(6, { |n| ~winterTone.(pitches[n], partials, ratios[n]) * weights[n] });
            tone = Mix(tones) * 0.5;
            tone = ~winterFilter.(tone, cutoff * (1 + (contour * 0.3)));
            // 气流与音共用起落包络；弱奏的气流额外变轻。全层共用一个带通粉噪声源。
            tone = tone + (breath * strength * (0.3 + (0.7 * contour)) * weights.abs.sum.clip(0,1));
            if(blinkEnabled) { handoff = Ramp.kr((Latch.kr(epoch, hit)-epoch).abs < 0.5, 0.008) };
            handoff = handoff * ((Latch.kr(resumeEpoch, hit)-resumeEpoch).abs < 0.5);
            panned = Pan2.ar(tone * env * strength * gain * handoff, (slot%3-1)*0.25);
            [panned, panned * Latch.kr(lowest, hit), (env + (0.00001*active)) * strength * handoff,
                Pan2.ar(Select.ar(lane, tones) * 0.5 * strength * gain, (slot%3-1)*0.25),
                Select.kr(lane, pitches)]
        });
        raw = Mix(voices.collect(_[0]));
        lift = Mix(voices.collect(_[1]));
        selected = Latch.kr(~winterStrongest.(voices.collect(_[2])), challenge[\start]);
        heldHz = Select.kr(selected, voices.collect(_[4]));
        ~winterChallengeReply.(challenge, heldHz);
        held = 2.collect { |ch| Select.ar(selected, voices.collect { |v| v[3][ch] }) };
        held = LPF.ar(~winterFilter.(held, cutoff) * 0.018, 3600) * 0.9;
        // 先轻推饱和，再压暗高频。饱和在输出衰减之前才会产生可听的泛音。
        tape = LPF.ar(((raw + (lift*0.07)) * 0.65).tanh / 0.65, 3600) * 0.018;
        room = ~winterRoom.(tape * challenge[\normal], [0.45,0.65], 2400, 3400,
            lift * 0.00324 * challenge[\normal], roomLevel);
        signal = ~winterRoomMix.(room[0], room[1]);
        signal = (signal * challenge[\normal]) + (held * challenge[\blend]);
        eq = BPeakEQ.ar(signal, 650, \chordEqRq.kr(1.2).clip(0.1,3), \chordEqDb.kr(-2.5).clip(-12,0));
        signal = Select.ar(\liminalMix.ir(0), [signal, eq]);
        ~winterOutput.(signal);
    })
};

// 历史录音的逐音协议，保留原来的 36 个尾音槽。
~winterLegacyMotives = { |name, blinkEnabled=false, source=\winter|
    SynthDef(name, {
        var gate = \gate.kr(1), bank = \voicingBank.kr(0);
        var target = ~winterFrequencies.(bank)[0].clip(40,1400);
        var requestedHit = \noteTrigger.tr(0) * gate;
        var challenge = ~winterChallenge.(requestedHit, gate);
        var trigger = requestedHit * (1 - challenge[\active] + challenge[\start]);
        var count = PulseCount.kr(trigger), current = (count-1) % 36;
        var previous = Delay1.kr(Latch.kr(target, trigger));
        var interval = \noteInterval.kr(0), adaptive = interval > 0;
        var atk = \noteAttack.kr(0.35), rel = \noteRelease.kr(2.2);
        var attack = Select.kr(adaptive, [atk, (interval*0.3).min(atk)]);
        var decay = Select.kr(adaptive, [1, (interval*0.6).min(1)]);
        var release = Select.kr(adaptive, [rel, (interval * \noteReleaseRatio.ir(2.5)).min(rel)]);
        var glide = \voicingCrossfade.kr(0.04).clip(0.001,0.25);
        var color = ~winterBrightness.(), liminal = \liminalMix.ir(0);
        var woodwind = 0, makeTone, neighbor, neighborPitch, tremble, fade, duration = 0;
        var voices, selected, sustained, mono, follower, filtered, dry, room, diffuse, signal;
        // 在构建 SynthDef 时选音源。采样版本只计算它用到的一个漂移量。
        if(source == \bowedVibraphone) {
            var ratio = 2 ** (SinOsc.kr(0.06, 1.2, 4 * liminal) / 1200);
            makeTone = { |freq, dest| ~winterBowedVibraphoneTone.(freq, dest, color[0], ratio) };
        } {
            var partials, ratios = ~winterDrift.(0, liminal);
            woodwind = \woodwind.ir(0);
            partials = ~winterWeights.(color[0], woodwind);
            makeTone = { |freq| ~winterTone.(freq, partials, ratios) };
        };
        if(blinkEnabled) {
            tremble = \trembleTrigger.tr(0) * gate * (1-challenge[\active]);
            duration = \trembleDuration.kr(0.12).max(0.008);
            fade = \trembleFade.kr(0.02).clip(0.002, duration*0.5);
            neighborPitch = Latch.kr(\trembleFrequency.kr(440), tremble).clip(40,1400);
            neighbor = makeTone.(neighborPitch, neighborPitch);
        };
        voices = Array.fill(36, { |slot|
            var active = (current-slot).abs < 0.5, hit = trigger * active;
            var pitch = Latch.kr(target, hit);
            var start = Latch.kr(Select.kr(count > 1, [target, previous]), hit).clip(40,1400);
            var progress = (Sweep.kr(hit) / glide).clip(0,1);
            var freq = start * ((pitch.clip(40,1400) / start) ** progress);
            var timed = Trig1.kr(hit, 1.6) * Select.kr(\releaseOnNextNote.kr(0), [1, active]);
            var syncHold = Trig1.kr(hit, interval.min(1.6) + duration) * active;
            var hold = Select.kr(Latch.kr(adaptive, hit), [timed, syncHold]) * gate;
            var env = EnvGen.kr(Env.adsr(Latch.kr(attack, hit), Latch.kr(decay, hit), 0.85,
                Latch.kr(release, hit), curve: \sine), hold);
            var tone;
            freq = Select.kr(challenge[\active], [freq, Latch.kr(freq, challenge[\start])]);
            tone = makeTone.(freq, pitch);
            if(blinkEnabled) {
                var blend = EnvGen.ar(Env([0,1,1,0], [fade, duration-(2*fade), fade], \lin), tremble * active);
                var inDip = Latch.kr(A2K.kr(blend) > 0.5, challenge[\start]);
                tone = tone + ((neighbor-tone) * Select.ar(challenge[\active], [blend, K2A.ar(inDip)]));
                freq = Select.kr(inDip * challenge[\active], [freq, neighborPitch]);
            };
            [tone * env, tone, ~winterNotePriority.(count, hit, hold, env), freq]
        });
        mono = Mix(voices.collect(_[0]));
        selected = Latch.kr(~winterStrongest.(voices.collect(_[2])), challenge[\start]);
        ~winterChallengeReply.(challenge, Select.kr(selected, voices.collect(_[3])));
        sustained = ~winterFilter.(Select.ar(selected, voices.collect(_[1])), \cutoffHz.kr(2400) * color[1]);
        // 从干声读力度。强音打开低通，尾音随之变暗；回声不会再次顶开滤波器。
        follower = Amplitude.kr(mono, 0.025, 0.18).clip(0,1);
        if(source != \bowedVibraphone) {
            var air = BPF.ar(Hasher.ar(Phasor.ar(0,1,0,1048576)), 1900 + (color[0]*650), 0.75);
            mono = mono + (air * follower * 0.18 * woodwind);
        };
        filtered = ~winterFilter.(mono, \cutoffHz.kr(2400) * color[1] * (0.78 + (0.95 * follower)));
        dry = Pan2.ar(filtered * 0.009, 0.08);
        room = ~winterRoom.(dry * challenge[\normal], [0.31,0.47], 4600, 6200);
        diffuse = AllpassC.ar(room[1], 0.04, [0.013,0.023], 0.12);
        signal = ~winterRoomMix.(room[0], diffuse);
        signal = (signal * challenge[\normal]) + Pan2.ar(sustained * 0.00765 * challenge[\blend], 0.08);
        signal = Select.ar(liminal, [signal, BPeakEQ.ar(HPF.ar(signal, 250), 510, 1.15, -2.5)]);
        ~winterOutput.(signal, challenge[\blend]);
    })
};

// B 独享一个回声环。单声道发送先到左边，交叉反馈后到右边，再折回左边。
~winterMotiveRoom = { |dry, beat|
    var back = LocalIn.ar(2);
    var send = dry.sum * 0.55;
    var times = Lag.kr(beat.clip(0.16, 2), 0.3) * [0.375, 0.625];
    var echo = DelayC.ar([send + (back[1]*0.36), back[0]*0.78], 1.3, times);
    var direct, octave, wet;
    echo = LPF.ar(HPF.ar(echo, \delayHighpassHz.kr(240)), 4600);
    LocalOut.ar(echo);
    direct = dry + (echo * Lag.kr(\delayMix.kr(0.65).clip(0,1), 0.04) * 0.58);
    // 在混响入口混入高八度，保住干声的原音高。每层只计算一次移调和混响。
    send = direct.sum * 0.5;
    octave = PitchShift.ar(HPF.ar(send, 420), 0.18, 2, 0.006, 0.009);
    wet = GVerb.ar(send + (LPF.ar(octave, 6500) * \shimmerMix.kr(0.55).clip(0,1)),
        48, \reverbTime.kr(6).clip(0.2,30), 0.55, 0.5, 26, 0, 0.18, 0.72, 64);
    ~winterRoomMix.(direct, LPF.ar(HPF.ar(wet, \reverbHighpassHz.kr(260)), 6800))
};

// 触发器在起音前混合六种律动。noteRegion 是这个音实际采用的弹法。
// P4 有自己的八个长音槽，密集的阶梯音不会抢走仍在滑行的音。所有音共用原来的房间。
~winterMotives = { |name, blinkEnabled=false, source=\winter, archived=false|
    SynthDef(name, {
        var gate = \gate.kr(1);
        var region = if(archived) { \motiveRegion.kr(0) } { \noteRegion.kr(0) }.clip(0,5);
        var requestedHit = \noteTrigger.tr(0) * gate;
        var audibleHit = requestedHit * (1 - \sensorMuted.kr(0));
        var challenge = ~winterChallenge.(audibleHit, gate);
        // During the short entry fade only outgoing sound may reach the return.
        // Once fully faded, run the normal slots silently to the current beat.
        var entering = challenge[\active] * (challenge[\normal] > 0) * (1-challenge[\start]);
        var hit = requestedHit * (1-entering);
        var heard = audibleHit * (1-challenge[\active]+challenge[\start]);
        var serial = PulseCount.kr(hit);
        var slots = if(archived, 8, 16);
        var current = if(archived) { (PulseCount.kr(hit)-1) % 8 } { \noteSlot.kr(0) };
        var color = ~winterBrightness.(), beat = \beatSeconds.kr(2/3);
        var levels = if(archived) {
            var morph = \morphSeconds.kr(0.35).clip(0.02,1.5);
            Array.fill(6, { |i| VarLag.kr((region-i).abs < 0.5, morph, warp: \sine).sqrt })
        };
        var attack = Select.kr(region, [0.012,0.006,0.007,0.048,0.003,0.55]);
        var release = Select.kr(region, [0.15,0.32,0.08,0.42,0.065,6.8]);
        var shade = Select.kr(region, [1.1,1.8,0.43,0.88,2.0,0.92]);
        var gain = Select.kr(region, [1.0,0.93,1.3,0.93,1.14,0.64]);
        var makeTone, neighbor, neighborPitch, neighborPhase = DC.ar(0), dip = 0, dipSlot = 0;
        var voices, selected, dry, room, sustained, blend = challenge[\blend], start = challenge[\start];
        var capture, sounding, pitch, sampleTarget, pan, level, filterScale, phase;
        if(source == \bowedVibraphone) {
            makeTone = { |f, dest, tap, reset=0, from=0|
                ~winterBowedVibraphoneTone.(f, dest, color[0], 1, tap, reset, from)
            };
        } {
            var partials = ~winterWeights.(color[0], \woodwind.ir(0));
            makeTone = { |f| ~winterTone.(f, partials, 1!6) };
        };
        if(blinkEnabled) {
            var tremble = \trembleTrigger.tr(0) * gate * (1-challenge[\active]);
            var duration = \trembleDuration.kr(0.12).max(0.008);
            var fade = \trembleFade.kr(0.02).clip(0.002, duration*0.5);
            neighborPitch = Latch.kr(\trembleFrequency.kr(440), tremble);
            neighbor = makeTone.(neighborPitch, neighborPitch, { |pos| neighborPhase = pos });
            dipSlot = Latch.kr(\trembleSlot.kr(0).clip(0,slots-1), tremble);
            dip = EnvGen.ar(Env([0,1,1,0], [fade,duration-(2*fade),fade], \sine), tremble);
        };
        voices = Array.fill(slots, { |slot|
            var strike = hit * ((current-slot).abs < 0.5);
            var lane = Latch.kr(region, strike);
            var target = Latch.kr(\noteFrequency.kr(440), strike).clip(40,1400);
            var origin = Latch.kr(\glideOrigin.kr(220), strike).clip(40,1400);
            var hold = Latch.kr(\noteHold.kr(0.12), strike).max(0.008);
            var arc = (Sweep.kr(strike) / (hold*0.82).max(0.08)).clip(0,1);
            var freq = Select.kr((lane-5).abs < 0.5, [target, origin * ((target/origin) ** arc)]);
            var keyDown = Trig1.kr(strike, hold) * gate;
            var env = EnvGen.kr(Env.asr(Latch.kr(attack, strike), 1, Latch.kr(release, strike), \sine), keyDown);
            var tone, panned, pos = DC.ar(0), dest = target, filterScale = Latch.kr(shade, strike);
            var pan = Latch.kr(\notePan.kr(0), strike);
            var level = Latch.kr(\noteStrength.kr(1) * gain, strike);
            if(archived) { level = level * Select.kr(lane, levels) } {
                pan = pan + SinOsc.kr(0.021 + (slot*0.0007), slot*1.7, 0.028);
            };
            tone = makeTone.(freq, target, { |position| pos = position });
            if(blinkEnabled) {
                var bend = dip * ((dipSlot-slot).abs < 0.5);
                var onNeighbor = A2K.kr(bend) > 0.5;
                tone = tone + ((neighbor-tone) * bend);
                freq = Select.kr(onNeighbor, [freq, neighborPitch]);
                dest = Select.kr(onNeighbor, [target, neighborPitch]);
                pos = Select.ar(onNeighbor, [pos, neighborPhase]);
            };
            tone = ~winterFilter.(tone, \cutoffHz.kr(3200) * color[1] * filterScale);
            panned = Pan2.ar(tone * level * 0.008, pan);
            (dry: panned * env, rank: ~winterNotePriority.(serial, strike, keyDown, env),
                sounding: (keyDown + (env > 0.001)).clip(0,1), freq: freq, dest: dest,
                phase: pos, pan: pan, level: level, shade: filterScale)
        });
        selected = ~winterStrongest.(voices.collect(_[\rank]));
        sounding = Select.kr(selected, voices.collect(_[\sounding])) * (1 - \sensorMuted.kr(0));
        capture = { |key, last|
            Latch.kr(Select.kr(sounding, [Latch.kr(last, heard), Select.kr(selected, voices.collect(_[key]))]), start)
        };
        pitch = capture.(\freq, \noteFrequency.kr(440));
        sampleTarget = capture.(\dest, \noteFrequency.kr(440));
        pan = capture.(\pan, \notePan.kr(0));
        level = capture.(\level, \noteStrength.kr(1) * gain);
        filterScale = capture.(\shade, shade);
        // Continue from the selected sample's read head. The normal slot can
        // now be reused without moving or re-attacking the sustained note.
        phase = Select.ar(selected, voices.collect(_[\phase]));
        sustained = makeTone.(pitch, sampleTarget, nil, start, phase);
        sustained = ~winterFilter.(sustained, \cutoffHz.kr(3200) * color[1] * filterScale);
        sustained = Pan2.ar(sustained * level * 0.008, pan);
        ~winterChallengeReply.(challenge, pitch);
        dry = Mix(voices.collect(_[\dry]));
        room = ~winterMotiveRoom.(dry * challenge[\normal], beat);
        ~winterOutput.((room * challenge[\normal]) + (sustained * blend * 0.85), blend);
    })
};

// 兼容实时演奏、旧录制和离线导出的构建入口。角色只在构建时选择一次。
~winterField = { |name, role, blinkEnabled=false, source=\winter, regional=false|
    switch(role,
        \A, { ~winterGround.(name, blinkEnabled) },
        \B, { if(regional) { ~winterMotives.(name, blinkEnabled, source, true) }
            { ~winterLegacyMotives.(name, blinkEnabled, source) } },
        { Error("Unknown Winter role: " ++ role).throw })
};
