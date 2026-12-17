"""Generates src/main/index.ux: the page markup plus one CSS rule per sprite,
positioned from src/assets/sprites.json (written by make_muse.py). The page
logic, logic/life.js, is inlined into the <script> block.

Notes on the Glyphix renderer:
  - CSS class names must not contain digits (".z1" is silently ignored);
  - toggling visibility works with :show; animating :opacity did not;
  - on the real watch a <div> with a :transform is drawn as an opaque layer
    (black where nothing is drawn), so a transformed div must never sit on
    top of the picture: move things with transforms on the <image>s instead
    (images with transforms stay transparent).

Run:  python gen_ux.py <muse-app dir>
"""
import json
import os
import sys

ROOT = sys.argv[1]
SP = json.load(open(os.path.join(ROOT, "src/assets/sprites.json")))
L = SP["layers"]
FW, FH = SP["frame"]["w"], SP["frame"]["h"]

SCREEN_W, SCREEN_H = 368, 448
OY = 40                               # headroom above the frame for z's, hearts...
STAGE_W, STAGE_H = FW, FH + OY
STAGE_X, STAGE_Y = (SCREEN_W - STAGE_W) // 2, SCREEN_H - STAGE_H


def box(x, y, w, h):
    return f"left: {x}px; top: {y}px; width: {w}px; height: {h}px;"


def at(name, oy=OY):
    b = L[name]
    return box(b["x"], b["y"] + oy, b["w"], b["h"])


def face_box(name, oy=0):
    b = L[f"face_{name}"]
    return box(b["x"], b["y"] + oy, b["w"], b["h"])


FI, FWK, FC, CB = L["face_idle"], L["face_work"], L["face_close"], L["close_body"]
from PIL import Image
AOD = Image.open(os.path.join(ROOT, "src/assets/muse/aod_muse.png"))
rules = {
    "walk": box(STAGE_X, STAGE_Y, STAGE_W, STAGE_H),
    "stage": box(0, 0, STAGE_W, STAGE_H),
    "hop": box(0, 0, STAGE_W, STAGE_H),
    "breath": box(0, OY, FW, FH),
    "body": box(0, 0, FW, FH),
    "faceidle": face_box("idle"),
    "facework": face_box("work"),
    "part": box(0, 0, FI["w"], FI["h"]),
    "partwork": box(0, 0, FWK["w"], FWK["h"]),
    "paw": box(L["work_paw"]["x"], L["work_paw"]["y"], L["work_paw"]["w"], L["work_paw"]["h"]),
    "closeup": box(CB["x"], CB["y"], CB["w"], CB["h"]),
    "aodmuse": box((SCREEN_W - AOD.width) // 2, SCREEN_H - AOD.height - 44, AOD.width, AOD.height),
    "closebody": box(0, 0, CB["w"], CB["h"]),
    "faceclose": box(FC["x"] - CB["x"], FC["y"] - CB["y"], FC["w"], FC["h"]),
    "partclose": box(0, 0, FC["w"], FC["h"]),
}
CLS = {"z1": "zza", "z2": "zzb", "z3": "zzc", "sz1": "sza", "sz2": "szb", "sz3": "szc",
       "dot1": "dota", "dot2": "dotb", "dot3": "dotc"}                 # no digits in class names
for n in ("ring", "tear", "sweat", "heart", "z1", "z2", "z3", "sz1", "sz2", "sz3",
          "exclaim", "dot1", "dot2", "dot3"):
    rules[CLS.get(n, n)] = at(n)

css = "\n".join(f"  .{k} {{ position: absolute; {v} }}" for k, v in rules.items())
A = "/assets/muse/"

UX = f"""<template>
  <div class="root" on:click="onTap" on:keydown="onKey" on:wheel="onWheel" on:longpress="onLong" on:swipe="onSwipe">
    <text class="clock" :show="!aod" on:click="onClockTap">{{{{clock}}}}</text>
    <text class="aodclock" :show="aod">{{{{clock}}}}</text>
    <text class="mood" :show="!aod">{{{{mood}}}}</text>
    <image class="aodmuse" src="{A}aod_muse.png" :show="aod" :transform="aodT" />
    <div class="walk" :show="pose !== 'close' && !aod" :transform="walkT" transform.transition="{{duration: 2.6}}">
    <div class="stage" :transform="rollT" transform.transition="{{duration: 2.2, curve: 'ease-in-out'}}">
      <div class="hop" :transform="hopT" transform.transition="{{duration: 0.18}}">
        <image class="ring" src="{A}ring.png" :show="ringO > 0"
               :transform="ringT" transform.transition="{{duration: 0.7}}" />
        <div class="breath" :transform="breathT" transform.transition="{{duration: 1.8, curve: 'ease-in-out'}}">
          <image class="body" :src="'{A}body_' + (pose === 'close' ? 'idle' : pose) + '.png'" />
          <div class="faceidle" :show="pose === 'idle'">
            <image class="part" :src="'{A}idle_eyes_' + eyes + '.png'"
                   :transform="headT" transform.transition="{{duration: 0.6}}" />
            <image class="part" :src="'{A}idle_mouth_' + mouth + '.png'"
                   :transform="headT" transform.transition="{{duration: 0.6}}" />
          </div>
          <div class="facework" :show="pose === 'work'">
            <image class="partwork" :src="'{A}work_eyes_' + eyes + '.png'" />
            <image class="partwork" :src="'{A}work_mouth_' + mouth + '.png'" />
          </div>
          <image class="paw" src="{A}work_paw.png" :show="pose === 'work'"
                 :transform="pawT" transform.transition="{{duration: 0.08}}" />
        </div>
        <image class="tear" src="{A}tear.png" :show="tearO > 0" />
        <image class="sweat" src="{A}sweat.png" :show="sweatO > 0"
               :transform="sweatT" transform.transition="{{duration: 1.2}}" />
        <image class="heart" src="{A}heart.png" :show="heartO > 0"
               :transform="heartT" transform.transition="{{duration: 1.0}}" />
        <image class="zza" src="{A}z.png" :show="zz >= 1 && pose !== 'sleep'" />
        <image class="zzb" src="{A}z.png" :show="zz >= 2 && pose !== 'sleep'" />
        <image class="zzc" src="{A}z.png" :show="zz >= 3 && pose !== 'sleep'" />
        <image class="sza" src="{A}z.png" :show="zz >= 1 && pose === 'sleep'" />
        <image class="szb" src="{A}z.png" :show="zz >= 2 && pose === 'sleep'" />
        <image class="szc" src="{A}z.png" :show="zz >= 3 && pose === 'sleep'" />
        <image class="exclaim" src="{A}exclaim.png" :show="exO > 0"
               :transform="exT" transform.transition="{{duration: 0.25}}" />
        <image class="dota" src="{A}dot.png" :show="dots >= 1" />
        <image class="dotb" src="{A}dot.png" :show="dots >= 2" />
        <image class="dotc" src="{A}dot.png" :show="dots >= 3" />
      </div>
    </div>
    </div>
    <div class="closeup" :show="pose === 'close' && !aod" :transform="breathT" transform.transition="{{duration: 1.8}}">
      <image class="closebody" src="{A}close_body.png" />
      <div class="faceclose">
        <image class="partclose" :src="'{A}close_eyes_' + eyes + '.png'" />
        <image class="partclose" :src="'{A}close_mouth_' + mouth + '.png'" />
      </div>
    </div>
    <div class="bubble" if="bubble">
      <text class="say">{{{{say}}}}</text>
    </div>
    <text class="vmini" if="volMini">{{{{volLabel}}}}  {{{{volBar}}}}</text>
    <div class="volbox" if="volOn" on:click="onPanel">
      <text class="vbtn" on:click="onVolDown">－</text>
      <text class="vlabel">{{{{volLabel}}}}</text>
      <text class="vbtnr" on:click="onVolUp">＋</text>
      <text class="vbar">{{{{volBar}}}}</text>
      <text class="vmur" on:click="onMur">{{{{murLabel}}}}</text>
      <text class="vkeep" on:click="onKeep">{{{{keepLabel}}}}</text>
    </div>
  </div>
</template>

<style>
  .root {{ width: {SCREEN_W}px; height: {SCREEN_H}px; background-color: #000000; }}
  .clock {{ position: absolute; left: 0px; top: 18px; width: {SCREEN_W}px; height: 64px;
           font-size: 56px; color: #f4efe6; text-align: center; }}
  .aodclock {{ position: absolute; left: 0px; top: 70px; width: {SCREEN_W}px; height: 80px;
              font-size: 72px; color: #8c8a86; text-align: center; }}
  .mood {{ position: absolute; left: 0px; top: 84px; width: {SCREEN_W}px; height: 34px;
          font-size: 24px; color: #8f9bb8; text-align: center; }}
  .bubble {{ position: absolute; left: 14px; top: 14px; width: {SCREEN_W - 28}px; height: 150px;
            background-color: #1c2333; border-radius: 26px; padding: 14px; }}
  .say {{ width: {SCREEN_W - 56}px; font-size: 26px; color: #ffffff; text-align: center; }}
  .vmini {{ position: absolute; left: 14px; top: 170px; width: {SCREEN_W - 28}px; height: 32px;
           font-size: 18px; color: #8f9bb8; text-align: center; }}
  .volbox {{ position: absolute; left: 24px; top: 168px; width: 320px; height: 262px;
            background-color: #1c2333; border-radius: 28px; }}
  .vbtn {{ position: absolute; left: 8px; top: 8px; width: 76px; height: 76px; font-size: 52px; color: #ffffff; text-align: center; }}
  .vbtnr {{ position: absolute; left: 236px; top: 8px; width: 76px; height: 76px; font-size: 52px; color: #ffffff; text-align: center; }}
  .vlabel {{ position: absolute; left: 84px; top: 26px; width: 152px; height: 40px; font-size: 26px; color: #f4efe6; text-align: center; }}
  .vbar {{ position: absolute; left: 10px; top: 88px; width: 300px; height: 30px; font-size: 18px; color: #8f9bb8; text-align: center; }}
  .vmur {{ position: absolute; left: 30px; top: 126px; width: 260px; height: 56px; font-size: 28px; color: #ffffff;
          text-align: center; background-color: #2c3650; border-radius: 28px; }}
  .vkeep {{ position: absolute; left: 30px; top: 194px; width: 260px; height: 56px; font-size: 28px; color: #ffffff;
           text-align: center; background-color: #2c3650; border-radius: 28px; }}
  image {{ transparent: true; }}
  .walk, .stage, .hop, .breath, .faceidle, .facework, .closeup, .faceclose {{ transparent: true; }}
{css}
</style>

<script>
{{LIFE}}
</script>
"""
LIFE = open(os.path.join(ROOT, "logic/life.js")).read()
VP = os.path.join(ROOT, "src/assets/voice.json")
if os.path.exists(VP):                       # recorded clip lengths, for lip sync
    LIFE = LIFE.replace("const VOICE_MS = {} // filled by gen_ux",
                        "const VOICE_MS = " + json.dumps(json.load(open(VP))))
CP = os.path.join(ROOT, "logic/cloud.local.json")   # your relay's address: never published
if os.path.exists(CP):
    LIFE = LIFE.replace("const CLOUD = '' // filled by gen_ux",
                        "const CLOUD = " + json.dumps(json.load(open(CP)).get("url", "").rstrip("/")))
IP = os.path.join(ROOT, "logic/inwatch.local.json")  # only for the patched firmware (inwatch/)
if os.path.exists(IP) and json.load(open(IP)).get("enabled"):
    BUNDLE = open(os.path.join(ROOT, "inwatch/js/dist/musedirect.iife.js")).read()
    LIFE = LIFE.replace("const INWATCH = false // filled by gen_ux", "const INWATCH = true")
    NR = json.load(open(IP)).get("noiseRelay", "")
    if NR:
        LIFE = LIFE.replace("const NOISE_RELAY = '' // filled by gen_ux", "const NOISE_RELAY = " + json.dumps(NR))
        print("in-watch Muse: Noise WebSocket via the LAN relay")
    if json.load(open(IP)).get("phone"):
        # route A: Muse runs on the phone (assets/server.jsc); the watch app carries no museDirect
        LIFE = LIFE.replace("const PHONE = false // filled by gen_ux", "const PHONE = true")
        print("Muse on the phone: museDirect NOT bundled into the watch app")
    else:
        LIFE = LIFE.replace("/* MUSEDIRECT BUNDLE */", BUNDLE)
        print("in-watch Muse: museDirect bundled (%d bytes)" % len(BUNDLE))
UX = UX.replace("{LIFE}", LIFE)

with open(os.path.join(ROOT, "src/main/index.ux"), "w") as f:
    f.write(UX)
print("wrote", os.path.join(ROOT, "src/main/index.ux"))
