"""Run ordered engineering images through openJiuwen's visual question answering tool."""

import re

from openjiuwen.harness import VisionModelConfig
from openjiuwen.harness.tools import VisualQuestionAnsweringTool


class VisionError(ValueError):
    def __init__(self, message):
        super().__init__(message)
        match = re.search(r"(?:Error code:|HTTP)\s*([45]\d\d)\b", message, re.I)
        self.status_code = int(match[1]) if match else None


async def ask_images(config: VisionModelConfig, urls: list[str], question: str) -> str:
    tool = VisualQuestionAnsweringTool(vision_model_config=config)
    result = await tool.invoke({
        "image_path_or_url": urls[0] if len(urls) == 1 else urls,
        "question": question,
        # One joint visual answer keeps figure numbers and source evidence aligned.
        "include_ocr": False,
    })
    if not result.success:
        message = result.error or "视觉问答失败"
        if "timed out" in message.lower():
            raise TimeoutError(message)
        raise VisionError(message)
    return result.data["answer"].strip()
