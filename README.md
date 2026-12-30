# tModLoader ARM64 – fix di avvio su SteamOS / Linux ARM64

Risolve il blocco sulla schermata di caricamento di tModLoader su dispositivi ARM64 (Armada / SteamOS)
quando si avvia la build Windows tramite Proton 11 (ARM64) + FEX, e permette di caricare mod come
**TerraVoxel** avviando il gioco normalmente da Steam.

## Diagnosi

- La build Windows di tModLoader sotto Proton 11 ARM64 / FEX si ferma sempre subito dopo
  `Working Directory`, con il thread .NET 8 in `ntdll.dll` al 100% CPU: è un hang noto di
  CoreCLR sotto FEX, **non** dipende dalle mod.
- `DOTNET_EnableWriteXorExecute=0` nelle opzioni di avvio non risolve.
- La build **Linux ARM64 nativa** di tModLoader (`1.4.4.9+2026.10.3.1`, release GitHub
  `v2026.10.3.1`) inizializza FNA/SDL2/FAudio nativi in meno di un secondo.
- Il problema rimanente è `libsteam_api.so`: la build include Steamworks.NET 2025.162.4, ma
  la libreria ARM64 distribuita con Steamworks.NET.AnyCPU (SDK 164+) ha due conseguenze:
  1. non esporta più `SteamAPI_ISteamClient_GetISteamGameSearch` e
     `SteamAPI_ISteamClient_GetISteamMusicRemote` → `EntryPointNotFoundException`;
  2. i suoi wrapper `SteamAPI_ISteamClient_GetISteam*` usano slot della vtable `ISteamClient`
     più recenti di quelli di `SteamClient021` in `steamclient.so` → molte interfacce
     restituiscono `NULL` e tModLoader esce con *«Please ensure Steam is logged in and running»*.

## Soluzione

`patch_steam_api_arm64.py` modifica **solo una copia locale** di `libsteam_api.so` (nessun file
di sistema, nessuna modifica a Proton o a Steam):

- aggiunge i due export mancanti;
- redirige tutti i wrapper `SteamAPI_ISteamClient_GetISteam*` (tranne `GetISteamUtils`, che ha
  firma diversa) a `SteamAPI_ISteamClient_GetISteamGenericInterface`, che con
  `SteamClient021` risolve correttamente **tutte** le versioni di interfaccia richieste da
  Steamworks.NET 2025.162.4.

Tutti questi wrapper condividono la stessa ABI:

```c
void *SteamAPI_ISteamClient_GetISteamGenericInterface(
    ISteamClient *self, HSteamUser, HSteamPipe, const char *pchVersion);
```

Il patcher è scritto in Python puro (nessun compilatore, `objcopy` o root): ricostruisce
`.dynsym`, `.dynstr`, `.gnu.hash` e `.gnu.version`, corregge gli indici dei simboli nelle
rilocazioni e colloca le tabelle in un nuovo segmento `PT_LOAD` con `vaddr == file offset`,
aggiornando i tag dinamici e gli header di sezione. Verifica inoltre internamente ogni lookup
della `.gnu.hash` prima di scrivere l'output.

`steam-launch.sh` è lo script da indicare nelle Opzioni di avvio di Steam: ignora il comando
predefinito (che altrimenti avvierebbe Proton/FEX) ed esegue direttamente la build ARM64
nativa tramite `/usr/libexec/armada/armada-game-launch`.

## Installazione

1. Scaricare la release Linux ARM64 di tModLoader `v2026.10.3.1` da
   <https://github.com/tModLoader/tModLoader/releases/tag/v2026.10.3.1> ed estrarla in
   `~/.local/share/tModLoader-ARM64/`.
2. Assicurarsi che il runtime .NET 8 ARM64 sia presente in
   `~/.local/share/tModLoader-ARM64/dotnet` (lo script `start-tModLoader.sh` lo usa
   automaticamente).
3. Scaricare `libsteam_api.so` ARM64 dal tag `2026.164.3` di
   <https://github.com/Akarinnnnn/Steamworks.NET.AnyCPU>
   (SHA256 dell'originale: `179bfb241de94c0320755b558d91edb0004f72d98bf7ad6f1147f9ada835dcbc`).
4. Applicare la patch e sostituire la libreria inclusa:

   ```sh
   python3 patch_steam_api_arm64.py libsteam_api_arm64.so libsteam_api.so
   cp libsteam_api.so \
     ~/.local/share/tModLoader-ARM64/Libraries/steamworks.net.anycpu/2025.162.4/runtimes/linux/lib/net8.0/libsteam_api.so
   ```

   SHA256 atteso della libreria patchata:
   `750ec55c28891aa4831d8be335d1cc113221db08ef789d77253b2b107d08f4a3`.
5. Copiare `steam-launch.sh` in `~/.local/share/tModLoader-ARM64/` e renderlo eseguibile:

   ```sh
   cp steam-launch.sh ~/.local/share/tModLoader-ARM64/
   chmod +x ~/.local/share/tModLoader-ARM64/steam-launch.sh
   ```
6. In Steam → **Proprietà di tModLoader**:
   - **Compatibilità**: rimuovere l'override Proton (usare il nativo Linux);
   - **Opzioni di avvio**:
     `/home/<tuo-utente>/.local/share/tModLoader-ARM64/steam-launch.sh %command%`
   (Su Armada Steam potrebbe anteporre automaticamente `/usr/libexec/armada/armada-game-launch`;
   è compatibile, lo script lo ignora.)
7. Copiare i file `.tmod` in `~/.local/share/Terraria/tModLoader/Mods/` e abilitarli dal menu
   Mod di tModLoader (oppure creare `enabled.json` con ad es. `["TerraVoxel"]`).

Avviando tModLoader da Steam, `Natives.log` conferma
`Loaded '.../Steam/linuxarm64/steamclient.so' OK` e il gioco raggiunge il menu principale
caricando le mod senza errori fatali.

## File

- `patch_steam_api_arm64.py` – patcher ELF AArch64 per `libsteam_api.so`.
- `steam-launch.sh` – wrapper per le Opzioni di avvio di Steam.
