~winterPartials = Array.fill(6, { |index| (index+1) ** -1.65 });

~winterTone = { |frequency, partials|
    var f = frequency.clip(40,1400);
    Mix(Array.fill(6, { |i|
        var partial = f*(i+1);
        SinOsc.ar(partial.min(20000), 0, partials[i] * (partial < 20000))
    }))
};

~winterFilter = { |tone, contour, cutoff, resonance, cutoffGain|
    RLPF.ar(tone, (cutoff.clip(500,7500) * (1 + (contour*0.3)) * cutoffGain).clip(500,7500),
        resonance.clip(0.7,2).reciprocal)
};

// Persistent role synths: immutable pitch per overlapping envelope, shared FX.
~winterField = { |name, role, blinkEnabled=false|
    var isB = role == \B, capacity = if(role == \B) { 36 } { 6 };
    var driftEnabled = blinkEnabled and: { isB.not };
    SynthDef(name, { |out=0, gate=1, transportAlive=1, outputTrim=0.42,
        reverbMix=0.4, reverbTime=9, noteAttack=0.8, noteRelease=5,
        cutoffHz=1800, resonanceQ=1.1, chordAttack=2.5, chordRelease=6,
        associationBrightness=0, chordEnabled=1, sensorMuted=0, rolePeakLimit=0.7|
        var bank, frequencies, trigger, counter, voices, dry, feedback, echo, effectSend, wet, signal;
        var groups, shade, alive, brightness, basePartials, brightPartials, partialWeights, cutoffGain;
        var weights, tremble, neighborFrequency, trembleDuration, trembleFade;
        var driftStep, driftAttack, dryEpoch, ambienceLevel, releaseOnNextNote, previewHarmonicTilt;
        var continuous, woodwind, breath;
        bank = NamedControl.kr(\voicingBank, 0);
        frequencies = Select.kr(bank, [
            NamedControl.kr(\voiceFrequenciesA, 65.41!6),
            NamedControl.kr(\voiceFrequenciesB, 65.41!6)
        ]);
        weights = if(driftEnabled) {
            Select.kr(bank, [NamedControl.kr(\voiceWeightsA, [1,1,1,1,0,0]),
                NamedControl.kr(\voiceWeightsB, [1,1,1,1,0,0])])
        } { 1!6 };
        if(isB) { releaseOnNextNote = NamedControl.kr(\releaseOnNextNote, 0) };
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
        cutoffGain = Select.kr(associationBrightness.max(continuous), [shade.sqrt, 1]);
        trigger = if(isB) { NamedControl.tr(\noteTrigger, 0) } {
            (Changed.kr(bank) + Impulse.kr(0)) * chordEnabled
        } * gate;
        if(driftEnabled) {
            driftStep = NamedControl.tr(\driftStep, 0) * gate;
            driftAttack = NamedControl.kr(\driftAttack, 0.02);
            trigger = trigger.max(driftStep);
            dryEpoch = PulseCount.kr(driftStep);
            ambienceLevel = Ramp.kr(1 - (0.7 * NamedControl.kr(\driftFocus, 0)), 0.025);
        };
        counter = (PulseCount.kr(trigger)-1) % capacity;
        voices = Array.fill(capacity, { |slot|
            var hit, pitches, env, filterEnv, tone, holdGate, gains, count;
            var voiceAttack = if(isB) { noteAttack } { chordAttack }, directGain = 1;
            hit = trigger * ((counter-slot).abs < 0.5);
            pitches = Latch.kr(frequencies, hit);
            if(driftEnabled) {
                // Earlier pitches leave the direct mix; the shared delay and reverb keep ringing.
                var voiceEpoch = Latch.kr(dryEpoch, hit);
                directGain = Ramp.kr((voiceEpoch-dryEpoch).abs < 0.5, 0.008);
                voiceAttack = Latch.kr(Select.kr(driftStep, [chordAttack, driftAttack]), hit);
            };
            holdGate = if(isB) {
                Trig1.kr(hit, 1.6) * Select.kr(releaseOnNextNote, [1, (counter-slot).abs < 0.5])
            } { ((counter-slot).abs < 0.5) * gate };
            env = EnvGen.kr(Env.adsr(
                voiceAttack,
                if(isB) { 1 } { 2 },
                if(isB) { 0.85 } { 0.9 },
                if(isB) { noteRelease } { chordRelease }, curve: \sine), holdGate);
            filterEnv = EnvGen.kr(Env([0,1,0.3], [1.2,2.5], \sine), hit);
            count = if(isB) { 1 } { if(blinkEnabled) { 6 } { 4 } };
            gains = if(driftEnabled) { Latch.kr(weights, hit) } { weights };
            tone = Mix(Array.fill(count, { |n|
                ~winterTone.value(pitches[n], partialWeights) * gains[n] / if(isB) { 1 } { 2 }
            }));
            if(blinkEnabled and: { isB }) {
                // Crossfade only the slot that holds the newest note at the blink.
                var event = tremble * ((counter-slot).abs < 0.5) * gate;
                var neighbor = ~winterTone.value(Latch.kr(neighborFrequency, event), partialWeights);
                var mix = EnvGen.ar(Env([0,1,1,0], [trembleFade, trembleDuration-(2*trembleFade), trembleFade], \lin), event);
                tone = (tone * (1-mix)) + (neighbor * mix);
            };
            tone = ~winterFilter.value(tone, filterEnv, cutoffHz, resonanceQ, cutoffGain);
            Pan2.ar(tone * env * directGain, if(isB) { 0.08 } { (slot%3-1)*0.25 })
        });
        dry = Mix(voices) * if(isB) { 0.009 } { 0.018 };
        if(isB) {
            // A repeatable air sound follows the phrase and falls silent between notes.
            breath = BPF.ar(Hasher.ar(Phasor.ar(0, 1, 0, 1048576)), 1900 + (brightness * 650), 0.75);
            dry = dry + (breath * Amplitude.kr(dry, 0.03, 0.08) * 0.18 * woodwind);
        };
        feedback = LocalIn.ar(2);
        echo = DelayC.ar(dry + (feedback * 0.35), 0.7, [0.45,0.65]);
        echo = LPF.ar(HPF.ar(echo, 180), 2600);
        LocalOut.ar(echo);
        effectSend = dry + (echo * 0.32);
        wet = GVerb.ar(effectSend.sum*0.5, 60, reverbTime, 0.65, 0.5,
            30, 0, 0.12, 0.65, 80);
        wet = LPF.ar(HPF.ar(wet, 150), 3500);
        if(driftEnabled) {
            // Keep the effects fed; turn down only their audible return during the gesture.
            dry = dry + (echo * 0.32 * ambienceLevel);
            wet = wet * ambienceLevel;
        } { dry = effectSend };
        signal = XFade2.ar(dry, wet, reverbMix*2-1);
        alive = LagUD.kr(transportAlive, 0.15, 0.5);
        Out.ar(out, Limiter.ar(LeakDC.ar(signal) * outputTrim * alive * LagUD.kr(1-sensorMuted, 0.15, 0.5), rolePeakLimit));
    });
};
