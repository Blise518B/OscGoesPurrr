---
title: bHaptics
description: A bHaptics suit, sleeves or head straight over Bluetooth, without the bHaptics Player.
---

# bHaptics

OGP drives a bHaptics suit, sleeves, hands, feet or head straight over
Bluetooth: no bHaptics Player, no pairing in Windows. It plays your avatar's
bHaptics contacts, and OWO's too if you like.

Switch it on first: Settings → Features → **bHaptics — suit and sleeves over
Bluetooth**, or tick **A bHaptics suit or sleeves** in *What are you here
for?*. It's off by default. Its page is **Suits**, shared with OWO and the
haptic trackers.

![The Suits page](./img/suits.png)
*The Suits page: front and back, every bHaptics motor an orange dot, OWO's muscles purple patches, and a haptic tracker as a blue puck.*

## The body

The Suits page is a body, front and back. Every bHaptics motor is an orange
dot; OWO's muscles are purple patches around them; haptic trackers are blue
pucks.

- **Click** a part of her to set it up: its card opens beside her, with a line
  to it. A click on empty space closes it.
- **Press and hold** a dot to feel it.
- Each card says whether the avatar you wear has that part's contacts. A
  dashed amber ring marks what's missing.
- Touches light up as they land.

## Mixers

A dot normally plays its own contact. A mixer lets other things on your
avatar play it too: a PhysBone someone pulls, another contact, anything with
a parameter.

1. **Right-click** the dot. (Or click it, then **Add mixer…** on the card.)
2. For more dots than one, press **Whole left chest** (or whichever patch it
   sits in), or **Choose dots** and click them on her.
3. Press **+ Add source** and pick from the list. Pull the bone in VRChat and
   watch which value moves; `Tail_Stretch` is the PhysBone *Tail* being pulled.

Dots with a mixer have a white rim. It turns grey on an avatar that has none
of the mixer's sources; those dots then play their own touch as usual.

![A mixer on the left chest](./img/suit-mixer.png)
*A mixer on the left chest: the dots' own touch at half, and a PhysBone's stretch on top.*

On the card:

- **Their own touch** is how much of the dots' contact stays. A contact is
  all or nothing, so at 100 % a touched dot is already full and the sources
  can't add to it.
- **Add up** plays the touch and every source together, up to full.
  **Strongest** plays only the strongest of them.
- Each source has its **Amount**, a bar with what it reads **Now**, and
  **Hold to feel**. **Fine-tune** has **Starts at**, **Sensitivity** (a bone
  that never reads more than a third needs about × 3) and **Only while
  grabbed**.
- A PhysBone has four things to follow: **Stretch**, **Squish**, **Angle** and
  **Grabbed**. It needs a name in its *Parameter* field in Unity, and OGP
  reads it by that name.

The suit's **Anti-stuck** watches the sources too. A PhysBone that freezes
part-way is let go of after a second, and so is a radial left in the middle; a
PhysBone somebody keeps holding, or a Bool that stays on, plays for about ten
seconds and then fades. **anti-stuck** beside *Now* says when that happened.

If your avatar has PhysBones on its chest, the **Mixers** line under her offers
to set them up in one click. OWO never plays a mixer, only the touch itself.

## Connect

1. **Close the bHaptics Player.** A suit takes one connection at a time.
2. Switch the suit on.
3. Press **Connect** on the bHaptics card. **Connect when the app starts**
   does it every time from then on.

**Let go** hands the suit back to the Player or a game.

## What you have

**You have** lists the bHaptics parts: tick the ones you own. Only those
show on her. A vest is ticked by default, and a part that connects ticks
itself.

## Your avatar's contacts

All of these work, with no setup:

- the official bHaptics avatar package (`bOSC/v2…`);
- older bHapticsOSC setups;
- with **Also feel OWO's contacts** on (the default), the OWO avatar package's
  contacts play the bHaptics motors around them.

**Zone routes** send an SPS zone or one of your
[SPS Sources](../toys/toys-page.md#sps-sources) to a part of the body, for
both suits: **Add route**, then its zone, type and gain.

## Safety

- If OGP stops sending, the suit goes quiet within a quarter of a second.
- Off, VRChat going silent, [Off while away](../settings/away.md) and the
  suit's own [anti-stuck](../toys/toy-safety.md) (its **Anti-stuck** card in
  the bHaptics frame, with its own times) hold the suit too. The OWO suit has
  its own in the OWO frame.
- **Tell VRChat** sends `OGP/BHapticsConnected`, and one per part. See
  ["It's connected" parameters](../avatar/connected-parameters.md).
