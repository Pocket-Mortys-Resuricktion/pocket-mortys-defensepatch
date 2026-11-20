# Fix The Defense Bug in Pocket Morty's v2.35.0 - 2.41.0

This bug is caused by a typo in the game's code. Basically whenever the game needs to calculate the defense stat, it calls a part of the code which calculates this, which is spelled Defence but the devs renamed it Defense so when the code calls for Defence it can't find it which results in all Morty's base stat of defense being zero. So with this bug, the only things that influence defense is EV and IV.

## Quick start

1. Go to releases and download the release for the version you want.
2. Extract it and install the APK.
3. open Android/data/ and place the com.<something>.<something> here, this is the game's data folder. It comes with the assets needed along with a singleplayer save that has already completed the tutorial.
If you're on Android 11+ download Shizuku, I recommend this fork https://github.com/thedjchi/Shizuku, set it up, and find a compatible file manager and give it permmission in Shizuku, this will let you access the data folder.
4. If the game has an infinite loading screen, close the game, turn off Wifi/Data and reopen it. Once you're past it you can turn back on Wifi/Data.
5. Enjoy!

## Make your own Copy
### Requirements

- Python 3.8 or newer (no extra packages needed)
- A JDK (Java 8 or newer; 17 recommended). Needed for `java` and `keytool`
- `uber-apk-signer-1_3_0.jar` in the same folder as the script
  (`--dry-run` and `--no-sign` work without Java or the jar)
Now we can get started:
1. You need something to decompile, recompile, merge split APKs, and sign APKs, I recommend https://github.com/AndnixSH/APKToolGUI
2. You need your own APK of Pocket Morty's from 2.35.0 to 2.41.0, no other versions contain the bug. These versions are mostly split APKs so use APKTool to merge your target version first before working on anything.
3. Download the patch_defencebase.py script in the repo
4. Run the script on your APK with `--no-sign`.
(The script uses uber-apk-signer automatically but due to a lot of the changes needed for each APK, it's easier to skip and use APKTool.)
5. Open APKTool and select the patched APK and decompile it.
6. Go inside the folder it created and open `AndroidManifest.xml`
7. Search for "PairIP" and remove every line that contains it. If you do not find it, you can ignore this.
8. Search `com.turner.pocketmorties` and replace every reference of it with something else like `com.penis.muckers` this changes the apps idenity and allows for duplicate installs.
9. Search now for `com.android.launcher3.permission.RECEIVE_LAUNCH_BROADCASTS`. It appears twice, once in a <permission> line and once in a <uses-permission> line. Change com.android.launcher3 to something like `com.penis.muckers.permission.RECEIVE_LAUNCH_BROADCASTS`, using the same package name you chose earlier.
10. Compile the game now with APKTool and make sure it signs the APK.
11. Install the APK and run it. This will create its data folder. You will need to supply your own asset bundles and AssetBundle.dat folder.
12. Once you have both of them, place your "Shared" folder in <game's data folder>/files/UnityCache/, and place the AssetBundle.dat file into <game's data folder>/files
13. The game may have an infinite loading screen, disabling wifi/data then restarting the app can bypass this. The game may later ask to agree to their ToS which asks for wifi so you'll have to re-enable wifi/data after getting passed the load screen.

## Disclaimer

Unofficial fan tool, not affiliated with the game's developers.
