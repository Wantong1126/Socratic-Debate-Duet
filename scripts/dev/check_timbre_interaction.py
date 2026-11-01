"""Developer check: render fixed sounds to see whether colour hides brightness.

Analysis only; no performance sound parameter tuning. This is not a daily demo.
Run from repository root: python -m scripts.dev.check_timbre_interaction
"""
import json
from pathlib import Path
import subprocess

import numpy as np
from scipy.io import wavfile

from src.sdd.mapping_audition import ROOT, find_sclang, fresh_alpha_check_output
from src.sdd.mapping_render import sc_atom, score_for
from src.sdd.music_mapping import MusicMapping, load_config


def main():
    output = fresh_alpha_check_output(ROOT/'reports/dev/timbre_interaction')
    output.mkdir(parents=True)
    config = dict(load_config(), fragment_seconds=12.)
    jobs = []
    for colour in (0., .5, 1., 1.5, 2.):
        for amount in (0., 1.):
            result = MusicMapping('brightness', config).update(amount, 0)
            result['controls']['musicColour'] = colour
            # Dry core comparison avoids reverb state obscuring spectrum.
            # This is a render score override, never a performance config edit.
            result['controls']['musicReverbMix'] = 0
            row = dict(result, t=0., valid=True, reimagination={'reimagination_amount':0.})
            score, duration = score_for(dict(config=config, frames=[row]))
            path = output/f'colour_{colour:g}_brightness_{amount:g}.wav'
            jobs.append([str(path), duration, score])
    script = r'''(
var root, library, config, preset, definition, jobs, runJob, index, options;
root = ROOT;
thisProcess.interpreter.executeFile(root +/+ "sound/eeg_harmonic_field_v2_core.scd");
library = thisProcess.interpreter.executeFile(root +/+ "sound/eeg_harmonics_manual_config.scd");
config = thisProcess.interpreter.executeFile(root +/+ "config/eeg_organism_v2.scd");
preset = library[\presets][config[\basePreset]].copy;
config[\synthOverrides].keysValuesDo { |key,value| preset[key]=value };
preset[\harmonicGroups] = config[\harmonicGroups];
preset[\voiceCapacity] = config[\voiceCapacity];
preset[\auditionColours] = true;
config[\betaProfiles][config[\betaProfile]].keysValuesDo { |key,value| preset[key]=value };
definition = ~makeEegOrganismV2HarmonicFieldSynthDef.value(\mappingRender, preset);
jobs = JOBS;
options = ServerOptions.new;
options.numOutputBusChannels=2; options.numInputBusChannels=0;
options.sampleRate=48000; options.memSize=262144; options.numWireBufs=1024;
index=0;
runJob = {
    var job, score;
    if(index >= jobs.size) { "COMBINATION_SCAN_COMPLETE".postln; 0.exit } {
        job=jobs[index];
        score = [[0.0, [\d_recv, definition.asBytes]]] ++ job[2];
        Score(score).recordNRT(oscFilePath: job[0]++".osc", outputFilePath: job[0],
            sampleRate:48000, headerFormat:"WAV", sampleFormat:"float", options:options,
            duration:job[1], action:{ index=index+1; runJob.value });
    };
};
runJob.value;
)'''.replace('ROOT', sc_atom(str(ROOT))).replace('JOBS', sc_atom(jobs))
    path = output/'render_scan.scd'
    path.write_text(script, encoding='utf-8')
    with (output/'render.log').open('w', encoding='utf-8') as log:
        subprocess.run([find_sclang(), '-D', str(path)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            timeout=180, check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    text = (output/'render.log').read_text(encoding='utf-8', errors='replace')
    assert 'COMBINATION_SCAN_COMPLETE' in text and 'ERROR:' not in text
    results = []
    for colour in (0., .5, 1., 1.5, 2.):
        spectra = []
        for amount in (0., 1.):
            rate, audio = wavfile.read(output/f'colour_{colour:g}_brightness_{amount:g}.wav')
            active = audio[int(rate*9):int(rate*11)].astype(float)
            assert np.isfinite(active).all() and np.max(abs(active)) > 1e-8
            mono = active.mean(axis=1)
            fft = abs(np.fft.rfft(mono*np.hanning(len(mono))))
            spectra.append(fft/np.linalg.norm(fft))
        distance = float(np.linalg.norm(spectra[1]-spectra[0]))
        results.append(dict(colour=colour, normalized_spectral_distance_low_vs_high=distance,
            brightness_branch_weight_at_target=max(0., 1-colour)))
    report = dict(method='actual SynthDef NRT render; identical voicing; dry output; FFT 9-11s after settling',
        results=results, simultaneous_control_complete=False,
        finding='colour >= 1 replaces brightness-controlled groups with fixed-spectrum colour wavetables',
        minimal_proposal='split each colour palette into the same four harmonic-group buffers and apply current musicGroups to each palette before normalization and colour interpolation; retain old endpoints for independent auditions; render and listen before adopting',
        comfort='not assessed; approved brightness endpoint still requires comfort test')
    (output/'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(str(output.resolve()))
    print(json.dumps(report))


if __name__ == '__main__':
    main()
