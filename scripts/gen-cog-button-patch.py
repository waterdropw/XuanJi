#!/usr/bin/env python3
"""Generate patches/cog/0.18.5/060-drm-input-button-code-normalize.patch.

Run INSIDE the xuanji-build container with the repo at /repo and the
buildroot build tree at /output (docker volume). The "a" side is the
cog-0.18.5 tree exactly as buildroot prepared it (patches 010-050
applied); the "b" side adds the pointer button-code normalization.
Generating the diff against the real build tree guarantees the patch
applies cleanly in the build.

Cleanup note: temporary copies live in /tmp inside the container.
"""
import shutil
import subprocess
import sys
from pathlib import Path

SRC = Path("/output/build/cog-0.18.5/platform/drm/cog-platform-drm.c")
PATCH_OUT = (Path("/repo") / "buildroot-external/patches/cog/0.18.5"
             / "060-drm-input-button-code-normalize.patch")
WORK = Path("/tmp/cog-patch-gen")

base_file = WORK / "a" / "cog-platform-drm.c"
new_file = WORK / "b" / "cog-platform-drm.c"

WORK.mkdir(parents=True, exist_ok=True)
base_file.parent.mkdir(parents=True, exist_ok=True)
new_file.parent.mkdir(parents=True, exist_ok=True)

# 反向剥掉仓库里上一版 060（若有），保证基于未含本补丁的树生成 diff。
if PATCH_OUT.exists():
    rev = subprocess.run(
        ["patch", "-R", "-p1", "-d", str(SRC.parent.parent.parent), "-i", str(PATCH_OUT)],
        capture_output=True, text=True)
    if rev.returncode != 0:
        sys.exit(f"failed to reverse previous 060 patch: {rev.stdout}{rev.stderr}")

shutil.copyfile(SRC, base_file)
src = SRC.read_text()

old_btn = '''static void
input_handle_pointer_button_event (struct libinput_event_pointer *pointer_event)
{
    g_debug("input: button %d state %d at %.0f,%.0f",
            libinput_event_pointer_get_button(pointer_event),
            libinput_event_pointer_get_button_state(pointer_event),
            cursor.x, cursor.y);
    struct wpe_input_pointer_event event = {
        .type = wpe_input_pointer_event_type_button,
        .time = libinput_event_pointer_get_time(pointer_event),
        .x = cursor.x,
        .y = cursor.y,
        .button = libinput_event_pointer_get_button(pointer_event),
        .state = libinput_event_pointer_get_button_state(pointer_event),
        .modifiers = 0,
    };

    wpe_view_backend_dispatch_pointer_event(wpe_view_data.backend, &event);
}
'''
new_btn = '''/* 璇玑补丁：按钮码归一化 + 按住按钮的 modifiers 位图。WebKit 的 libwpe
 * 事件桥（Shared/libwpe/WebEventFactory.cpp）只识别 1/2/3 按钮码，且
 * MouseEvent.buttons 由 modifiers 位图计算；libinput 上报的是 evdev 码
 * （BTN_LEFT=0x110…），恒 0 的 modifiers 会把按钮映射成
 * WebMouseEventButton::None——pointerdown/mousedown/mouseup 照常派发，
 * 但 click 只对主键派发，导致监听 click 的官方组件永不触发。归一化后
 * 指针设备（含 QEMU virtio-tablet 注入）恢复正常；真实触摸屏走 touch
 * 管道（PointerEventManager），不受本补丁影响。 */
static unsigned int
input_normalize_button_code (unsigned int evdev_button)
{
    switch (evdev_button) {
    case 0x110: /* BTN_LEFT */
        return 1;
    case 0x111: /* BTN_RIGHT */
        return 2;
    case 0x112: /* BTN_MIDDLE */
        return 3;
    default:
        return evdev_button;
    }
}

static uint32_t
input_button_modifier (unsigned int button)
{
    switch (button) {
    case 1:
        return wpe_input_pointer_modifier_button1;
    case 2:
        return wpe_input_pointer_modifier_button2;
    case 3:
        return wpe_input_pointer_modifier_button3;
    default:
        return 0;
    }
}

static void
input_handle_pointer_button_event (struct libinput_event_pointer *pointer_event)
{
    unsigned int button =
        input_normalize_button_code (libinput_event_pointer_get_button (pointer_event));
    unsigned int pressed = libinput_event_pointer_get_button_state (pointer_event);
    uint32_t modifier = input_button_modifier (button);

    if (pressed)
        input_pressed_button_modifiers |= modifier;
    else
        input_pressed_button_modifiers &= ~modifier;

    g_debug("input: button %u state %u at %.0f,%.0f",
            button, pressed, cursor.x, cursor.y);
    struct wpe_input_pointer_event event = {
        .type = wpe_input_pointer_event_type_button,
        .time = libinput_event_pointer_get_time(pointer_event),
        .x = cursor.x,
        .y = cursor.y,
        .button = button,
        .state = pressed,
        .modifiers = input_pressed_button_modifiers,
    };

    wpe_view_backend_dispatch_pointer_event(wpe_view_data.backend, &event);
}
'''
assert old_btn in src, "button handler not found in build-tree source"
src = src.replace(old_btn, new_btn)

old_motion_decl = '''static void
input_handle_pointer_motion_event(struct libinput_event_pointer *pointer_event, bool absolute)'''
new_motion_decl = '''/* 璇玑补丁：按住按钮的 modifiers 位图，由 button 事件维护、motion 事件透传。 */
static uint32_t input_pressed_button_modifiers = 0;

static void
input_handle_pointer_motion_event(struct libinput_event_pointer *pointer_event, bool absolute)'''
assert old_motion_decl in src, "motion handler signature not found"
src = src.replace(old_motion_decl, new_motion_decl)

old_motion = '''.type = wpe_input_pointer_event_type_motion,
        .time = libinput_event_pointer_get_time(pointer_event),
        .x = cursor.x,
        .y = cursor.y,
        .button = 0,
        .state = 0,
        .modifiers = 0,
    };'''
new_motion = '''.type = wpe_input_pointer_event_type_motion,
        .time = libinput_event_pointer_get_time(pointer_event),
        .x = cursor.x,
        .y = cursor.y,
        .button = 0,
        .state = 0,
        .modifiers = input_pressed_button_modifiers,
    };'''
assert old_motion in src, "motion dispatch not found in build-tree source"
src = src.replace(old_motion, new_motion)
new_file.write_text(src)

diff = subprocess.run(
    ["diff", "-u",
     "--label", "a/platform/drm/cog-platform-drm.c",
     "--label", "b/platform/drm/cog-platform-drm.c",
     str(base_file), str(new_file)],
    capture_output=True, text=True)
if diff.returncode != 1:
    sys.exit(f"unexpected diff exit code {diff.returncode}: {diff.stderr}")
PATCH_OUT.parent.mkdir(parents=True, exist_ok=True)
PATCH_OUT.write_text(diff.stdout)
print(f"wrote {PATCH_OUT} ({len(diff.stdout.splitlines())} lines)")
