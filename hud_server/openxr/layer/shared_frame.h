// Reads the HUD picture Wingman shares with the game. The writer is hud_server/openxr/shared_frame.py.
#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <vector>

#ifdef _WIN32
#include <windows.h>
#else
// macOS only for the test, the layer itself is for Windows and Linux.
#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>
#endif

struct FrameHeader {
    uint32_t magic;
    uint32_t sequence;   // odd while the writer is at it
    uint32_t heartbeat;  // keeps changing while Wingman runs
    uint32_t anchor;     // 0: in front of the head, 1: fixed in the room, 2: left wrist, 3: right wrist
    uint32_t width;      // pixels, 0 when nothing is shown
    uint32_t height;
    float x;             // center of the picture in meters, from the middle of the view
    float y;
    float distance;
    float panel_width;   // size of the picture in meters
    float panel_height;
    float above_hand;    // on a wrist: from the hand up to the picture's lower edge, in meters
    uint32_t reserved[4];
};
static_assert(sizeof(FrameHeader) == 64, "the same layout as in shared_frame.py");

class SharedFrame {
public:
    static constexpr uint32_t kMagic = 0x31485857;  // "WXH1"
    static constexpr size_t kMaxPixels = 2048 * 2048;
    static constexpr uint32_t kMaxSide = 4096;
    static constexpr size_t kSize = sizeof(FrameHeader) + kMaxPixels * 4;

    ~SharedFrame() { close(); }

    // Brings `header` and `pixels` up to date. False: keep what you have, or nothing is shared (see alive()).
    bool read(FrameHeader& header, std::vector<uint8_t>& pixels) {
        if (!open()) return false;
        const FrameHeader now = load();
        if (now.magic != kMagic) {
            close();
            return false;
        }
        if (now.heartbeat != heartbeat_) {
            heartbeat_ = now.heartbeat;
            last_beat_ = Clock::now();
        } else if (!alive()) {
            close();  // Wingman was closed or crashed. Holding on would keep its memory from going away.
            return false;
        }
        if ((now.sequence & 1) || (known_ && now.sequence == sequence_)) return false;
        const size_t count = size_t(now.width) * now.height;
        if (now.width > kMaxSide || now.height > kMaxSide || count > kMaxPixels) return false;
        std::vector<uint8_t> copy(count * 4);
        if (count) std::memcpy(copy.data(), view_ + sizeof(FrameHeader), copy.size());
        std::atomic_thread_fence(std::memory_order_acquire);
        if (load().sequence != now.sequence) return false;  // Overwritten meanwhile, the next frame gets it.
        pixels.swap(copy);
        header = now;
        sequence_ = now.sequence;
        known_ = true;
        return true;
    }

    // Where the player wants the HUD right now, also while there is nothing to see. 0 when Wingman does not run.
    static uint32_t wanted_anchor() {
        SharedFrame frame;
        if (!frame.open()) return 0;
        const FrameHeader now = frame.load();
        return now.magic == kMagic ? now.anchor : 0;
    }

    // Wingman runs and has written lately.
    bool alive() const { return view_ && Clock::now() - last_beat_ < std::chrono::seconds(3); }

private:
    using Clock = std::chrono::steady_clock;

    FrameHeader load() const {
        FrameHeader header;
        std::memcpy(&header, view_, sizeof(header));
        std::atomic_thread_fence(std::memory_order_acquire);
        return header;
    }

    bool open() {
        if (view_) return true;
        const auto now = Clock::now();
        if (tried_ && now - last_try_ < std::chrono::milliseconds(500)) return false;
        tried_ = true;
        last_try_ = now;
#ifdef _WIN32
        handle_ = OpenFileMappingA(FILE_MAP_READ, FALSE, "WingmanAI_HudFrame");
        if (!handle_) return false;
        view_ = static_cast<const uint8_t*>(MapViewOfFile(handle_, FILE_MAP_READ, 0, 0, kSize));
#else
        const int file = shm_open("/WingmanAI_HudFrame", O_RDONLY, 0);
        if (file < 0) return false;
        void* view = mmap(nullptr, kSize, PROT_READ, MAP_SHARED, file, 0);
        ::close(file);
        view_ = view == MAP_FAILED ? nullptr : static_cast<const uint8_t*>(view);
#endif
        if (!view_) {
            close();
            return false;
        }
        known_ = false;
        return true;
    }

    void close() {
#ifdef _WIN32
        if (view_) UnmapViewOfFile(view_);
        if (handle_) CloseHandle(handle_);
        handle_ = nullptr;
#else
        if (view_) munmap(const_cast<uint8_t*>(view_), kSize);
#endif
        view_ = nullptr;
    }

#ifdef _WIN32
    HANDLE handle_ = nullptr;
#endif
    const uint8_t* view_ = nullptr;
    bool tried_ = false;
    Clock::time_point last_try_{};
    Clock::time_point last_beat_{};
    uint32_t heartbeat_ = 0;  // Kept when closed: a picture whose writer stands still does not come back.
    uint32_t sequence_ = 0;
    bool known_ = false;
};
