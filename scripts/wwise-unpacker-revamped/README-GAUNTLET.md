# Why this is here, and why nothing calls it

This is a fork of the Wwise-Unpacker project (`bnkextr`, `ww2ogg`, `vgmstream-cli`),
kept as a **third-party reference toolset for other games**, not as part of the
Gauntlet toolchain.

Gauntlet ships **no Wwise content**: none of `wwise_bank` / `wwise_stream` /
`wwise_dep` / `wwise_metadata` hashes to a resource type in the catalogue (0 rows
each), there is no `BKHD`/`HIRC` magic in the install, the exported bodies, the
pre-Slayer snapshots or their `.stream` sidecars, and `gauntlet.exe` carries no
`Wwise`/`Audiokinetic` string.  Gauntlet's audio is Bitsquid's own: the `ugg`
resource (16-byte header then raw Ogg), the Stingray music themes (`xml`), and the
`timpani_bank` / `timpani_master` resources (FINDINGS 71).

So: leave it switched off.  The scripts in `scripts/` and the sweeps in
`hashcracker/sweeps/` are the toolchain; this folder is a shelf.
