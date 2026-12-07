# XuanJi: Naming and Positioning

> Language: English translation of the [Chinese original](../naming.md) — the Chinese docs under `docs/` are primary for local development.

Related docs: [Architecture & Implementation Plan](architecture.md) · [Product Form Factors & Scenarios](product-scenarios.md) · [Development & Debugging Guide](development.md)

## 📜 Origin of the Name

**From the *Book of Documents* ("Shun Dian"): "With the xuanji-yuheng in hand, the seven governors are brought into alignment."**

XuanJi was the pivotal instrument of antiquity for observing celestial phenomena and aligning the myriad stars; the many screens are like stars, and XuanJi is their pivot — "aligning the seven governors" is precisely the classical archetype of multi-screen collaboration and fleet management.

Furthermore, Su Hui of the Former Qin created the *Xuanji Tu* (Poem of the Armillary Sphere), weaving 840 characters into brocade as palindromes — a timeless masterpiece of "weaving information into the medium" — mirroring this platform's architectural philosophy of "weaving the UI into the screen" (UI as protocol).

Disambiguation: this is **not Dimensity (天玑) — it is the pivot of the Big Dipper.**

## 🧭 Positioning: Platform

The deliverable is not just device firmware, but the complete capability set of "device-side runtime + edge hub + cloud services + fleet management", supporting multiple product form factors. The device-side system is the platform's sharpest differentiator — "not an App solution, but a minimal operating system purpose-built for Web rendering".

```
XuanJi Platform                    ← external positioning, commercial narrative
├── XuanJi OS                      ← device-side minimal system (Buildroot + WPE + Cog)
├── XuanJi Shu                     ← edge hub (home/store/campus gateway)
└── XuanJi Chen                    ← cloud services (management, delivery, AI, OTA)
```

> The one-liner: **"XuanJi: the pivot of many screens, aligning all devices."**
