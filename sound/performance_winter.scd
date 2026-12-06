~winterPartials = Array.fill(6, { |index| (index+1) ** -1.65 });

~winterDetune = { |seed, enabled|
    Array.fill(6, { |i|
        var key = (seed*73) + (i*137);
        var rate = 0.045 + ((key % 37) * 0.003);
        var phase = ((key % 101) / 101) * 2pi;
        var depth = if(i == 0) { 0 } { 3 + (key % 5) };
        2 ** (SinOsc.kr(rate, phase, depth * enabled) / 1200)
    })
};

~winterTone = { |frequency, partials, detune|
    var f = frequency.clip(40,1400);
    Mix(Array.fill(6, { |i|
        var partial = f*(i+1)*detune[i];
        SinOsc.ar(partial.min(20000), 0, partials[i] * (partial < 20000))
    }))
};

// The selected audition's recorded, looped sustains; buffers are loaded before playing.
~winterBowedVibraphoneTone = { |frequency, brightness, detune|
    var thresholds, index, buffer, rootHz, rate, position, recorded, softened;
    thresholds = Array.fill(~winterSampleRoots.size-1, { |i|
        (~winterSampleRoots[i] * ~winterSampleRoots[i+1]).sqrt
    });
    index = Mix(thresholds.collect({ |threshold| frequency > threshold }));
    buffer = Select.kr(index, ~winterSampleBuffers);
    rootHz = Select.kr(index, ~winterSampleRoots);
    rate = (frequency.clip(40,1400) / rootHz) * BufRateScale.kr(buffer) * detune[1];
    position = Phasor.ar(0, rate, 0, BufFrames.kr(buffer));
    recorded = BufRd.ar(1, buffer, position, 1, 4);
    softened = LPF.ar(recorded, ((frequency*4)+650).clip(900,6000));
    (softened * (1-brightness)) + (recorded * brightness)
};

~winterFilter = { |tone, contour, cutoff, resonance, cutoffGain|
    RLPF.ar(tone, (cutoff.clip(500,7500) * (1 + (contour*0.3)) * cutoffGain).clip(500,7500),
        resonance.clip(0.7,2).reciprocal)
};

// Persistent role synths: immutable pitch per overlapping envelope, shared FX.
~winterField = { |name, role, blinkEnabled=false, source=\winter|
    var isB = role == \B, capacity = if(role == \B) { 36 } { 6 };
    var driftEnabled = blinkEnabled and: { isB.not };
    var sampledB = isB and: { source == \bowedVibraphone };
    SynthDef(name, { |out=0, gate=1, transportAlive=1, outputTrim=0.42,
        reverbMix=0.4, reverbTime=9, delayMix=1,
        cutoffHz=1800, resonanceQ=1.1, chordAttack=2.5, chordRelease=6,
        associationBrightness=0, chordEnabled=1, sensorMuted=0, rolePeakLimit=0.7|
        var bank, frequencies, trigger, counter, voices, dry, feedback, echo, effectSend, wet, signal;
        var groups, shade, alive, brightness, basePartials, brightPartials, partialWeights, cutoffGain;
        var weights, tremble, neighborFrequency, trembleDuration, trembleFade;
        var driftStep, driftAttack, dryEpoch, ambienceLevel, releaseOnNextNote, previewHarmonicTilt;
        var continuous, woodwind, breath, liminalMix, noteInterval, noteAttack, noteRelease;
        var noteReleaseRatio, driftLowest, liftSend, separated, makeTone;
        var onsetCount, voicingCrossfade, chordSlotGain, normalizeChord;
        var delayHighpassHz, reverbHighpassHz;
        liminalMix = NamedControl.ir(\liminalMix, 0);
        bank = NamedControl.kr(\voicingBank, 0);
        frequencies = Select.kr(bank, [
            NamedControl.kr(\voiceFrequenciesA, 65.41!6),
            NamedControl.kr(\voiceFrequenciesB, 65.41!6)
        ]);
        weights = if(isB.not) {
            Select.kr(bank, [NamedControl.kr(\voiceWeightsA, [1,1,1,1,0,0]),
                NamedControl.kr(\voiceWeightsB, [1,1,1,1,0,0])])
        } { 1!6 };
        if(isB) {
            releaseOnNextNote = NamedControl.kr(\releaseOnNextNote, 0);
            noteInterval = NamedControl.kr(\noteInterval, 0);
            noteAttack = NamedControl.kr(\noteAttack, 0.35);
            noteRelease = NamedControl.kr(\noteRelease, 2.2);
            noteReleaseRatio = NamedControl.ir(\noteReleaseRatio, 2.5);
        };
        if(blinkEnabled and: { isB }) {
            tremble = NamedControl.tr(\trembleTrigger, 0);
            neighborFrequency = NamedControl.kr(\trembleFrequency, 440);
            trembleDuration = NamedControl.kr(\trembleDuration, 0.12);
            trembleFade = NamedControl.kr(\trembleFade, 0.02);
        };
        groups = Lag.kr(NamedControl.kr(\musicGroups, [1,1,1,1]), 0.35);
        shade = (groups[1] / groups[0].max(0.18)).clip(1, 5.6);
        continuous = NamedControl.ir(\continuousBrightness, 0);
        brightness = Select.kr(continuous, [
            ((shade-1) / ((1/0.18)-1)).clip(0,1) * associationBrightness,
            Lag.kr(NamedControl.kr(\alphaBrightness, 0.5).clip(0,1), 0.45)
        ]);
        basePartials = ~winterPartials;
        previewHarmonicTilt = NamedControl.ir(\previewHarmonicTilt, 0);
        brightPartials = [0.65, 0.56, 0.42, 0.30, 0.25, 0.19].collect({ |weight, index|
            weight * ((index+1) ** previewHarmonicTilt)
        });
        if(isB) {
            woodwind = NamedControl.ir(\woodwind, 0);
            // Round fundamental and hollow odd harmonics also follow the blink's neighbor note.
            basePartials = Select.kr(woodwind, [basePartials, [1, 0.12, 0.32, 0.045, 0.09, 0.02]]);
            brightPartials = Select.kr(woodwind, [brightPartials, [0.67, 0.41, 0.80, 0.13, 0.31, 0.08]]);
        };
        partialWeights = basePartials.collect({ |base, index| base + ((brightPartials[index]-base) * brightness) });
        partialWeights = partialWeights * (basePartials.squared.sum / partialWeights.squared.sum).sqrt;
        makeTone = { |frequency, detune|
            if(sampledB) {
                ~winterBowedVibraphoneTone.value(frequency, brightness, detune)
            } {
                ~winterTone.value(frequency, partialWeights, detune)
            }
        };
        cutoffGain = Select.kr(associationBrightness.max(continuous), [shade.sqrt, 1]);
        trigger = if(isB) { NamedControl.tr(\noteTrigger, 0) } {
            (Changed.kr(bank) + Impulse.kr(0)) * chordEnabled
        } * gate;
        if(driftEnabled) {
            driftStep = NamedControl.tr(\driftStep, 0) * gate;
            driftLowest = NamedControl.tr(\driftLowest, 0) * driftStep;
            driftAttack = NamedControl.kr(\driftAttack, 0.02);
            trigger = trigger.max(driftStep);
            dryEpoch = PulseCount.kr(driftStep);
            ambienceLevel = Ramp.kr(1 - (0.7 * NamedControl.kr(\driftFocus, 0)), 0.025);
        };
        onsetCount = PulseCount.kr(trigger);
        counter = (onsetCount-1) % capacity;
        if(isB.not) {
            voicingCrossfade = NamedControl.kr(\voicingCrossfade, 1.3).max(0.001);
            chordSlotGain = NamedControl.kr(\chordSlotGain, 1).clip(0,1);
            normalizeChord = NamedControl.ir(\normalizeChord, 0);
        };
        voices = Array.fill(capacity, { |slot|
            var hit, pitches, env, filterEnv, tone, holdGate, gains, count;
            var voiceAttack = chordAttack, voiceDecay = 2, voiceRelease = chordRelease, directGain = 1;
            var interval, adaptive, detunes, lowPoint = 0, panned, slotGain = 1;
            hit = trigger * ((counter-slot).abs < 0.5);
            pitches = Latch.kr(frequencies, hit);
            if(isB.not) {
                // One envelope does the entire handoff. EnvGen releases from
                // its current level, including an interrupted attack/decay.
                voiceAttack = Select.kr(onsetCount > 1, [chordAttack, voicingCrossfade]);
                voiceRelease = Select.kr(gate > 0, [chordRelease, voicingCrossfade]);
            };
            if(driftEnabled) {
                // Drift still has five deliberate strikes and its own short
                // direct handoff; the shared ambience keeps ringing.
                var voiceEpoch = Latch.kr(dryEpoch, hit);
                directGain = Ramp.kr((voiceEpoch-dryEpoch).abs < 0.5, 0.008);
                voiceAttack = Select.kr(driftStep, [voiceAttack, driftAttack]);
                voiceRelease = Select.kr(driftStep, [voiceRelease, chordRelease]);
                lowPoint = Latch.kr(driftLowest, hit) * directGain;
            };
            if(isB.not) { voiceAttack = Latch.kr(voiceAttack, hit) };
            holdGate = if(isB) {
                var isCurrent = (counter-slot).abs < 0.5;
                interval = Latch.kr(noteInterval, hit);
                adaptive = interval > 0;
                voiceAttack = Latch.kr(Select.kr(adaptive, [noteAttack, (interval*0.3).min(noteAttack)]), hit);
                voiceDecay = Select.kr(adaptive, [1, (interval*0.6).min(1)]);
                voiceRelease = Latch.kr(Select.kr(adaptive, [noteRelease, (interval*noteReleaseRatio).min(noteRelease)]), hit);
                // Give a last-moment tremble time to return. Normally the next note releases this slot first.
                Select.kr(adaptive, [
                    Trig1.kr(hit, 1.6) * Select.kr(releaseOnNextNote, [1, isCurrent]),
                    Trig1.kr(hit, interval.min(1.6) + if(blinkEnabled) { trembleDuration } { 0 }) * isCurrent * gate
                ])
            } { ((counter-slot).abs < 0.5) * gate };
            env = EnvGen.kr(Env.adsr(
                voiceAttack, voiceDecay,
                if(isB) { 0.85 } { 0.9 },
                voiceRelease, curve: \sine), holdGate);
            filterEnv = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            // A's channel chords have four to six notes in every playback mode.
            count = if(isB) { 1 } { 6 };
            detunes = Array.fill(count, { |n| ~winterDetune.value((slot*6)+n, liminalMix) });
            gains = if(isB.not) { Latch.kr(weights, hit) } { weights };
            if(isB.not) {
                // Scale before filtering/FX. Six-note chords no longer gain
                // extra power over four-note chords just from their size.
                slotGain = chordSlotGain * Select.kr(normalizeChord,
                    [1, 2 / gains.squared.sum.max(1).sqrt]);
            };
            tone = Mix(Array.fill(count, { |n|
                makeTone.value(pitches[n], detunes[n]) * gains[n] * slotGain / if(isB) { 1 } { 2 }
            }));
            if(blinkEnabled and: { isB }) {
                // Crossfade only the slot that holds the newest note at the blink.
                var event = tremble * ((counter-slot).abs < 0.5) * gate;
                var neighbor = makeTone.value(Latch.kr(neighborFrequency, event), detunes[0]);
                var mix = EnvGen.ar(Env([0,1,1,0], [trembleFade, trembleDuration-(2*trembleFade), trembleFade], \lin), event);
                tone = (tone * (1-mix)) + (neighbor * mix);
            };
            tone = ~winterFilter.value(tone, filterEnv, cutoffHz, resonanceQ, cutoffGain);
            panned = Pan2.ar(tone * env * directGain, if(isB) { 0.08 } { (slot%3-1)*0.25 });
            if(driftEnabled) { panned ++ (panned * lowPoint) } { panned }
        });
        dry = Mix(voices) * if(isB) { 0.009 } { 0.018 };
        if(driftEnabled) {
            liftSend = dry.copyRange(2,3);
            dry = dry.copyRange(0,1) + (liftSend * 0.07);
        };
        if(isB) {
            // A repeatable air sound follows the phrase and falls silent between notes.
            breath = BPF.ar(Hasher.ar(Phasor.ar(0, 1, 0, 1048576)), 1900 + (brightness * 650), 0.75);
            dry = dry + (breath * Amplitude.kr(dry, 0.03, 0.08) * 0.18 * woodwind);
        };
        feedback = LocalIn.ar(2);
        echo = DelayC.ar(dry + (feedback * 0.35), 0.7, [0.45,0.65]);
        // This single gain removes delay from both the direct and GVerb paths,
        // and from feedback. The original chord still feeds GVerb below.
        delayHighpassHz = NamedControl.kr(\delayHighpassHz, 180).clip(40,1000);
        echo = LPF.ar(HPF.ar(echo, delayHighpassHz), 2600) * delayMix.clip(0,1);
        LocalOut.ar(echo);
        effectSend = dry + (echo * 0.32);
        if(driftEnabled) { effectSend = effectSend + (liftSend * 0.18) };
        wet = GVerb.ar(effectSend.sum*0.5, 60, reverbTime, 0.65, 0.5,
            30, 0, 0.12, 0.65, 80);
        reverbHighpassHz = NamedControl.kr(\reverbHighpassHz, 150).clip(40,1000);
        wet = LPF.ar(HPF.ar(wet, reverbHighpassHz), 3500);
        if(driftEnabled) {
            // Keep the effects fed; turn down only their audible return during the gesture.
            dry = dry + (echo * 0.32 * ambienceLevel);
            wet = wet * ambienceLevel;
        } { dry = effectSend };
        signal = XFade2.ar(dry, wet, reverbMix*2-1);
        separated = if(isB) {
            BPeakEQ.ar(HPF.ar(signal, 250), 510, 1.15, -2.5)
        } {
            // BPeakEQ uses reciprocal Q: a larger rq makes the cut wider.
            BPeakEQ.ar(signal, 650, NamedControl.kr(\chordEqRq, 1.2).clip(0.1,3),
                NamedControl.kr(\chordEqDb, -2.5).clip(-12,0))
        };
        signal = Select.ar(liminalMix, [signal, separated]);
        alive = LagUD.kr(transportAlive, 0.15, 0.5);
        Out.ar(out, Limiter.ar(LeakDC.ar(signal) * outputTrim * alive * LagUD.kr(1-sensorMuted, 0.15, 0.5), rolePeakLimit));
    });
};
