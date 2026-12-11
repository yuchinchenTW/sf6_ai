"""Screen observations and action selection for Modern Mai."""

import math
import random

import cv2
import numpy as np


def resize(frame):
    return cv2.resize(frame, (640, 360), interpolation=cv2.INTER_AREA)


def locate(lab, colors):
    # Locate the densest horizontal cluster of costume pixels below the HUD.
    area = lab[74:324]
    mask = np.zeros(area.shape[:2], np.uint8)
    for color in colors:
        center = np.array(color, dtype=int)
        radius = np.array([28, 13, 13])
        mask |= cv2.inRange(area, np.maximum(0, center - radius).astype("uint8"),
                            np.minimum(255, center + radius).astype("uint8"))
    columns = np.count_nonzero(mask, axis=0)
    scores = np.convolve(columns, np.ones(31), mode="same")
    peak = int(np.argmax(scores))
    if scores[peak] < 24:
        return None
    # Reject a color shared by scenery or by another fighter across the stage.
    if np.any(scores[np.abs(np.arange(len(scores)) - peak) > 80] > scores[peak] * 0.8):
        return None
    lo, hi = max(0, peak - 24), min(len(columns), peak + 25)
    return float(np.average(np.arange(lo, hi), weights=columns[lo:hi]))


PATCH_RADIUS = 7


def patch_image(lab):
    small = cv2.resize(lab[74:324], (320, 125), interpolation=cv2.INTER_AREA)
    return cv2.copyMakeBorder(small, PATCH_RADIUS, PATCH_RADIUS, PATCH_RADIUS, PATCH_RADIUS,
                              cv2.BORDER_REPLICATE)


def costume_patches(lab, points):
    """Sample clothing texture and preserve the offset between chest and waist."""
    image = patch_image(lab)
    half_points = [(x // 2, (y - 74) // 2) for x, y in points]
    cx, cy = (sum(v) // 2 for v in zip(*half_points))
    result = []
    size = 2 * PATCH_RADIUS + 1
    for x, y in half_points:
        result.append({"dx": x - cx, "dy": y - cy, "pixels": image[y:y+size, x:x+size].tolist()})
    return result


def locate_patches(image, patches):
    scores = np.zeros((125, 320), np.float32)
    for facing in (1, -1):
        aligned = []
        for part in patches:
            template = np.asarray(part["pixels"], dtype=np.uint8)
            if facing < 0:
                template = cv2.flip(template, 1)
            diff = cv2.matchTemplate(image, template, cv2.TM_SQDIFF)
            # Allow a small change in posture between the two clothing samples.
            quality = np.exp(-np.maximum(diff, 0) / (template.size * 22**2))
            quality = cv2.dilate(quality, np.ones((5, 3), np.uint8))
            shift = np.float32([[1, 0, -facing * part["dx"]], [0, 1, -part["dy"]]])
            aligned.append(cv2.warpAffine(quality, shift, (320, 125)))
        scores = np.maximum(scores, np.sqrt(aligned[0] * aligned[1]))
    columns = scores.max(axis=0)
    peak = int(columns.argmax())
    strength = columns[peak]
    if strength < 0.48 or columns[np.abs(np.arange(320) - peak) > 22].max() >= strength * 0.94:
        return None
    nearby = (columns >= strength * 0.97) & (np.abs(np.arange(320) - peak) <= 16)
    return float(np.mean(np.flatnonzero(nearby)) * 2)


def positions(frame, profile):
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
    if "patches" not in profile:
        return tuple(locate(lab, colors) for colors in profile["colors"])
    image = patch_image(lab)
    found = []
    for parts, colors in zip(profile["patches"], profile["colors"]):
        x = locate_patches(image, parts)
        found.append(locate(lab, colors) if x is None else x)
    return tuple(found)


def bar_strip(frame, bar):
    y, left, right = bar["line"]
    return np.median(frame[y-1:y+2, left:right+1], axis=0)


def health(frame, bar):
    difference = np.max(np.abs(bar_strip(frame, bar) - np.asarray(bar["full"])), axis=1)
    return float(np.mean(difference < 48))


def observe(frame, profile):
    mine, theirs = positions(frame, profile)
    if mine is None or theirs is None or abs(mine - theirs) < 5:
        return None
    distance = abs(mine - theirs) / profile["close"]
    zone = "close" if distance <= 1.25 else "mid" if distance <= 2.3 else "far"
    return zone, ("right" if mine < theirs else "left")


# Prior weights represent the initial practice mix at each distance.
MIX = {
    "close": {"throw": 5, "tech": 4, "light": 2, "medium": 1, "guard": 1},
    "mid": {"walk": 6, "guard": 2, "light": 1, "medium": 1},
    "far": {"walk": 1},
}


def choose(zone, policy):
    actions = MIX[zone]
    values = policy.get(zone, {})
    weights = [w * math.exp(8 * values.get(a, {}).get("value", 0))
               for a, w in actions.items()]
    return random.choices(list(actions), weights=weights)[0]


def learn(policy, zone, action, hp_before, hp_min):
    dealt = hp_before[1] - hp_min[1]
    taken = hp_before[0] - hp_min[0]
    reward = max(-0.35, min(0.35, dealt - taken))
    entry = policy.setdefault(zone, {}).setdefault(action, {"trials": 0, "value": 0.0})
    entry["trials"] += 1
    rate = max(0.12, 1 / (entry["trials"] + 2))
    entry["value"] += rate * (reward - entry["value"])
    return reward


def sequence(action, forward):
    """Pairs of held controls and duration in 60 Hz frames."""
    back = "left" if forward == "right" else "right"
    block = (back, "down")
    if action == "walk":
        return [((forward,), 8)]
    if action == "guard":
        return [(block, 20)]
    if action == "tech":
        return [(block, 6), ((*block, "throw"), 2), (block, 27)]
    if action == "throw":
        return [(("throw",), 3), ((), 66)]
    # Pulse attack through hitstop and cancel windows while holding Assist.
    count = 7 if action == "light" else 12
    return [(("assist", action), 2), (("assist",), 4)] * count + [((), 25)]
