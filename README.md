# Pocket Mortys Defense Patch
The defense bug causes the game to read all Morty's as having a base defense stat of 0. This causes very low defense for every Morty. The cause is literally a typo, the game internally refers to it as "defence" but the code that calculates the base defense into a stat got named "defense" leading to all Morty's having zero defense. 
## Setup
1. Download the version you want from the release tab
2. Put com.penis.muckers into your Android/data/ folder
3. Install the APK
4. If you get stuck behind the loading screen, close the app, turn off wifi, then open it. Once you're pass the loading, you can enable wifi.
5. Enjoy!
You can replace the player.dat with yours to get your save data. If you wanna fix your save and give mortys the defense they should have, you can use my save editor: https://pocket-mortys-resuricktion.github.io/PocketMortysSaveEditor/
## Build the APK yourself
### Requirements:
1. https://github.com/patrickfav/uber-apk-signer/releases
2. https://github.com/AndnixSH/APKToolGUI/releases
3. The APK version you wanna patch (2.35.0 - 2.41.0 are the versions that contain the bug)
4. Download this script: https://github.com/Pocket-Mortys-Resuricktion/pocket-mortys-defensepatch/edit/main/patch_defencebase.py
5. Python
6. Java 
### Building
1. Make sure the uber signer, and defense patching script are in the same folder by themselves.
2. Run APKTool, merge the apk and then decompile it.
3. Open the decompiled apk folder, and find AndroidManifest.xml
4. Open it in notepad and find any mention of pairip. If you find none then skip to step 7.
5. Delete every line that mentions it.
6. Now look up com.turner.pocketmorties and replace every mention of it with whatever. This changes the install location, might also be why pairIP stopped working, I didn't check.
OPTIONAL: search the base folder for any files with the name PairIP and delete all of them. Not sure if this is needed or not. If the APK opens google play when you open it then it is needed.
7. Use APKTool to recompile the folder into an APK.
8. Move the patched APK into the folder with uber signer and my script and run the script, it will spit out the new patched APK.
9. Either use adb and apktool to install it or transfer it over to your phone and install it.
10. Either go to releases, find the version for the one you just patched, and download the data folder, or you can supply your own asset bundle related files, the app won't load without them.

tada now mortys dont have fucked defense.
