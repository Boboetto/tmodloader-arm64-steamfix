# tModLoader ARM64: startup fix for SteamOS / Linux ARM64

Fixes tModLoader hanging on its loading screen on ARM64 devices (Armada / SteamOS) when the Windows build is started
through Proton 11 (ARM64) + FEX, and lets you load mods such as **TerraVoxel** by starting the game normally from Steam.

## Diagnosis

- Under Proton 11 ARM64 / FEX the Windows build of tModLoader always stops right after `Working Directory`, with the .NET 8
  thread in `ntdll.dll` at 100% CPU: a known CoreCLR hang under FEX. It does **not** depend on the mods.
- `DOTNET_EnableWriteXorExecute=0` in the launch options does not solve it.
- The **native Linux ARM64** build of tModLoader (`1.4.4.9+2026.10.3.1`, GitHub release `v2026.10.3.1`) starts native
  FNA/SDL2/FAudio in under a second.
- What remains is `libsteam_api.so`: the build includes Steamworks.NET 2025.162.4, but the ARM64 library shipped with
  Steamworks.NET.AnyCPU (SDK 164+) has two consequences:
  1. it no longer exports `SteamAPI_ISteamClient_GetISteamGameSearch` and
     `SteamAPI_ISteamClient_GetISteamMusicRemote` → `EntryPointNotFoundException`;
  2. its `SteamAPI_ISteamClient_GetISteam*` wrappers use slots of the `ISteamClient` vtable that are newer than those of
     `SteamClient021` in `steamclient.so` → many interfaces return `NULL` and tModLoader quits with
     *"Please ensure Steam is logged in and running"*.

## Solution

`patch_steam_api_arm64.py` changes **only a local copy** of `libsteam_api.so` (no system files, no changes to Proton or
Steam):

- it adds the two missing exports;
- it redirects every `SteamAPI_ISteamClient_GetISteam*` wrapper (except `GetISteamUtils`, which has a different signature)
  to `SteamAPI_ISteamClient_GetISteamGenericInterface`, which with `SteamClient021` correctly resolves **all** the
  interface versions that Steamworks.NET 2025.162.4 asks for.

All these wrappers share the same ABI:

```c
void *SteamAPI_ISteamClient_GetISteamGenericInterface(
    ISteamClient *self, HSteamUser, HSteamPipe, const char *pchVersion);
```

The patcher is written in pure Python (no compiler, `objcopy` or root): it rebuilds `.dynsym`, `.dynstr`, `.gnu.hash` and
`.gnu.version`, fixes the symbol indices in the relocations and places the tables in a new `PT_LOAD` segment with
`vaddr == file offset`, updating the dynamic tags and the section headers. It also checks every `.gnu.hash` lookup
internally before it writes the output.

`steam-launch.sh` is the script to put in Steam's launch options: it ignores the default command (which would start
Proton/FEX) and runs the native ARM64 build directly through `/usr/libexec/armada/armada-game-launch`.

## Installation

1. Download the Linux ARM64 release of tModLoader `v2026.10.3.1` from
   <https://github.com/tModLoader/tModLoader/releases/tag/v2026.10.3.1> and extract it to
   `~/.local/share/tModLoader-ARM64/`.
2. Make sure the .NET 8 ARM64 runtime is in `~/.local/share/tModLoader-ARM64/dotnet` (the `start-tModLoader.sh` script
   uses it automatically).
3. Download the ARM64 `libsteam_api.so` from tag `2026.164.3` of <https://github.com/Akarinnnnn/Steamworks.NET.AnyCPU>
   (SHA256 of the original: `179bfb241de94c0320755b558d91edb0004f72d98bf7ad6f1147f9ada835dcbc`).
4. Apply the patch and replace the included library:

   ```sh
   python3 patch_steam_api_arm64.py libsteam_api_arm64.so libsteam_api.so
   cp libsteam_api.so \
     ~/.local/share/tModLoader-ARM64/Libraries/steamworks.net.anycpu/2025.162.4/runtimes/linux/lib/net8.0/libsteam_api.so
   ```

   Expected SHA256 of the patched library:
   `750ec55c28891aa4831d8be335d1cc113221db08ef789d77253b2b107d08f4a3`.
5. Copy `steam-launch.sh` to `~/.local/share/tModLoader-ARM64/` and make it executable:

   ```sh
   cp steam-launch.sh ~/.local/share/tModLoader-ARM64/
   chmod +x ~/.local/share/tModLoader-ARM64/steam-launch.sh
   ```
6. In Steam → **tModLoader Properties**:
   - **Compatibility**: remove the Proton override (use native Linux);
   - **Launch options**:
     `/home/<your-user>/.local/share/tModLoader-ARM64/steam-launch.sh %command%`

   (On Armada, Steam may put `/usr/libexec/armada/armada-game-launch` in front by itself; that is fine, the script
   ignores it.)
7. Copy the `.tmod` files to `~/.local/share/Terraria/tModLoader/Mods/` and enable them in tModLoader's Mods menu (or
   create `enabled.json` with, for example, `["TerraVoxel"]`).

When tModLoader is started from Steam, `Natives.log` confirms `Loaded '.../Steam/linuxarm64/steamclient.so' OK` and the
game reaches the main menu, loading the mods without fatal errors.

## Files

- `patch_steam_api_arm64.py`: AArch64 ELF patcher for `libsteam_api.so`.
- `steam-launch.sh`: wrapper for Steam's launch options.
