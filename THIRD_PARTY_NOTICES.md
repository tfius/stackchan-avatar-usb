# Third-party notices

This repository does not contain the upstream firmware. `firmware/build.sh` clones it and applies the patches in
`firmware/patches/`, which keep every upstream copyright header intact.

| Project | Used for | License |
|---|---|---|
| [M5Stack StackChan](https://github.com/m5stack/StackChan) (pinned at `8d3675f`) | Base firmware the patches apply to: HAL, apps, avatar, xiaozhi integration | MIT, Copyright (c) 2026 M5Stack Technology CO LTD |
| [stackchan-gaze](https://github.com/lawrencewzen/stackchan-gaze) | Face tracker (`stackchan/tracking/`) and the motion/servo changes it needs, ported into the AVATAR.USB app by patch 0004 | MIT, Copyright (c) 2026 Lawrence |
| [ESP-DL human_face_detect](https://components.espressif.com/components/espressif/human_face_detect) | On-device face detection models (fetched by the ESP-IDF component manager) | See the component's license |
| [ESP-IDF](https://github.com/espressif/esp-idf) v6.1, [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) | Toolchain and upstream dependencies (fetched at build time) | Apache-2.0 / MIT |
