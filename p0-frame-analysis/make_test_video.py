# -*- coding: utf-8 -*-
"""生成一段 30 秒测试视频：模拟面试画面（背景+移动的矩形代表'身体动作'）。"""
import cv2
import numpy as np

path = r"D:\AI智能面试Demo\p0-frame-analysis\test_video.mp4"
W, H, FPS, SEC = 640, 360, 25, 30
vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
for i in range(FPS * SEC):
    frame = np.full((H, W, 3), (235, 238, 242), dtype=np.uint8)
    cv2.rectangle(frame, (60, 40), (W - 60, H - 40), (210, 224, 240), -1)
    # 模拟"人物"：头部圆 + 身体矩形，位置随时间缓慢移动
    x = W // 2 + int(40 * np.sin(i / 30))
    y = 110 + int(10 * np.cos(i / 25))
    cv2.circle(frame, (x, y), 35, (90, 60, 30), -1)
    cv2.rectangle(frame, (x - 55, y + 35), (x + 55, H - 50), (70, 90, 160), -1)
    vw.write(frame)
vw.release()
print("OK:", path)
