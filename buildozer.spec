[app]
title = Audio Downloader
package.name = audiodownloader
package.domain = org.audiodl
source.dir = .
source.include_exts = py,png,jpg,kv,atlas
version = 1.0
requirements = python3==3.11.5,hostpython3==3.11.5,kivy==2.3.0,requests,urllib3,charset-normalizer,idna,certifi,pyjnius,android
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,POST_NOTIFICATIONS
android.api = 33
android.minapi = 24
android.archs = arm64-v8a, armeabi-v7a
android.ndk = 25b
p4a.branch = v2024.01.21
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 1
