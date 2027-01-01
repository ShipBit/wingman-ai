// Where the HUD hangs when the player has it on a wrist.
#pragma once

#include <cmath>

#include "openxr_headers.h"

inline bool is_wrist(uint32_t anchor) { return anchor == 2 || anchor == 3; }

// A picture with its middle `up` meters above the hand, upright and turned to the eyes. So nobody has to turn the
// wrist, and a hand that tilts does not tilt the text.
inline XrPosef above_hand(const XrVector3f& hand, const XrVector3f& eyes, float up) {
    const XrVector3f middle{hand.x, hand.y + up, hand.z};
    const float x = eyes.x - middle.x;
    const float y = eyes.y - middle.y;
    const float z = eyes.z - middle.z;
    const float turn = std::atan2(x, z) / 2;
    const float tilt = -std::atan2(y, std::sqrt(x * x + z * z)) / 2;
    return {{std::cos(turn) * std::sin(tilt), std::sin(turn) * std::cos(tilt), -std::sin(turn) * std::sin(tilt),
             std::cos(turn) * std::cos(tilt)},
            middle};
}
