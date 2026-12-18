# -*- coding: utf-8 -*-
"""从本机一份真实可用的 STM32F103C8 Keil 工程中提炼出最小工程骨架。

只保留 TargetOption（器件/编译器/链接/输出设置），移除全部业务源码分组、
库路径与宏定义，替换为占位符，供配置器在任意机器上生成全新的点灯模板工程。
生成结果写入 assets/base.uvprojx。
"""
from __future__ import annotations

import os
import re

SOURCE = r"D:\32stm单片机\PWM驱动呼吸灯\Project.uvprojx"
HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(os.path.dirname(HERE), "assets")
OUT = os.path.join(ASSETS, "base.uvprojx")

# 工程 XML 中 <Groups> 开始之前的部分是 Target 头 + TargetOption；
# <Groups> 到 </Groups> 之间是源码分组，全部替换为两个最小文件的分组。
HEAD_END_MARK = "      <Groups>"

MIN_GROUPS = """      <Groups>
        <Group>
          <GroupName>Startup</GroupName>
          <Files>
            <File>
              <FileName>startup_stm32f10x_md.s</FileName>
              <FileType>2</FileType>
              <FilePath>.\\startup_stm32f10x_md.s</FilePath>
            </File>
          </Files>
        </Group>
        <Group>
          <GroupName>User</GroupName>
          <Files>
            <File>
              <FileName>main.c</FileName>
              <FileType>1</FileType>
              <FilePath>.\\main.c</FilePath>
            </File>
          </Files>
        </Group>
      </Groups>
"""

TAIL = """    </Target>
  </Targets>

  <RTE>
    <apis/>
    <components/>
    <files/>
  </RTE>

  <LayerInfo>
    <Layers>
      <Layer>
        <LayName>Project</LayName>
        <LayPrjMark>1</LayPrjMark>
      </Layer>
    </Layers>
  </LayerInfo>

</Project>
"""


def build() -> str:
    with open(SOURCE, "r", encoding="utf-8") as f:
        text = f.read()
    idx = text.find(HEAD_END_MARK)
    if idx < 0:
        raise RuntimeError("源工程未找到 <Groups> 标记，无法提炼骨架")
    head = text[:idx]

    rules = [
        (r"<TargetName>.*?</TargetName>", "<TargetName>{{TARGET_NAME}}</TargetName>"),
        (r"<Device>.*?</Device>", "<Device>{{DEVICE}}</Device>"),
        (r"<PackID>.*?</PackID>", "<PackID>{{PACK_ID}}</PackID>"),
        (r"<PackURL>.*?</PackURL>", "<PackURL>{{PACK_URL}}</PackURL>"),
        (r"<OutputName>.*?</OutputName>", "<OutputName>{{OUTPUT_NAME}}</OutputName>"),
        (r"<pArmCC>.*?</pArmCC>", "<pArmCC>{{CC_USED}}</pArmCC>"),
        (r"<pCCUsed>.*?</pCCUsed>", "<pCCUsed>{{CC_USED}}</pCCUsed>"),
        (r"<Define>.*?</Define>", "<Define></Define>"),
        (r"<IncludePath>.*?</IncludePath>", "<IncludePath></IncludePath>"),
    ]
    for pattern, repl in rules:
        head, n = re.subn(pattern, repl, head, count=1)
        if n != 1:
            raise RuntimeError("骨架替换失败: " + pattern)

    return head + MIN_GROUPS + TAIL


if __name__ == "__main__":
    os.makedirs(ASSETS, exist_ok=True)
    result = build()
    with open(OUT, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(result)
    print("written:", OUT)
    print("bytes:", os.path.getsize(OUT))
    print("placeholders:", sorted(set(re.findall(r"\{\{[A-Z_]+\}\}", result))))
