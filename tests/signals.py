"""Deterministic input for automated EEG checks; never participant evidence."""
import numpy as np


def eeg_samples(seconds, sample_rate=250.):
    t = np.arange(round(seconds*sample_rate))/sample_rate
    signals = []
    for index in range(6):
        slow = .5+.5*np.sin(2*np.pi*t/(7.+index)+index)
        frequency = 5.+index*2.+(22.-index)*slow
        phase = 2*np.pi*np.cumsum(frequency)/sample_rate
        signals.append((8.+20.*slow)*np.sin(phase)+(2.+index)*np.sin(2*np.pi*(35-index)*t))
    return np.column_stack((np.column_stack(signals),np.zeros((len(t),2)))),t
