# P13 Android cold-start proof

On 17 December 2026, two independent clean-cache runs passed in 74.09 s and 71.02 s.
Both used a disposable Android 37 emulator, Expo Go 54.0.8, the real local gateway,
and synthetic data. Every run verified the exact bearer reached the local endpoint
without recording it, then exercised voice simulation, editable read-back, an explicit
goal commit, separate exact approval/revocation, and zero executor effects.

The patched mobile package lock was
f892dcc6803f650b6edf45c0be0cc0985159ef88e5a07f9fad94811a6b2a594b.
A clean offline npm install, native TypeScript check and clean-cache Android Hermes
production export (583 modules) passed. The local Hermes bundle digest was
4c6a7210049c37a5bcbf0a69d17dfb14e402e6800f0bcffbd6cd90cd95f31076.
Metro's image-size v2 file-API adaptation applied automatically at install.
Synthetic screenshots for both runs are retained locally and are not included in the public repository.

This is evidence for local native functionality, not physical-device coverage or release approval.
