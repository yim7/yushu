from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image, ImageDraw

from tests.pdf_factory import make_pdf
from yushu.cli import main
from yushu.gemini_api import GeminiClient, GeminiConfig
from yushu.llm import ModelCallError, ModelConfigurationError, client_from_environment


class _FakeHttpResponse:
    def __init__(self, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers = headers or {"x-request-id": "req-test-123"}

    def read(self, _limit: int = -1) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _gemini_ok_response(
    structured: dict[str, Any],
    *,
    include_thought: bool = False,
    prompt_tokens: int = 120,
    candidates_tokens: int = 80,
    thoughts_tokens: int = 40,
) -> _FakeHttpResponse:
    parts: list[dict[str, Any]] = []
    if include_thought:
        parts.append({"text": "internal reasoning", "thought": True})
    parts.append({"text": json.dumps(structured, ensure_ascii=False)})
    return _FakeHttpResponse(
        {
            "responseId": "resp-gemini-001",
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"role": "model", "parts": parts},
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": candidates_tokens,
                "thoughtsTokenCount": thoughts_tokens,
            },
        }
    )


def _gemini_finish_reason_response(finish_reason: str) -> _FakeHttpResponse:
    return _FakeHttpResponse(
        {
            "responseId": f"resp-{finish_reason.lower()}",
            "candidates": [
                {
                    "finishReason": finish_reason,
                }
            ],
        }
    )


def _make_page_png(
    *,
    width: int = 400,
    height: int = 800,
    text_bands: tuple[tuple[int, int], ...] = ((80, 340), (420, 700)),
) -> bytes:
    """生成带水平文字暗带的测试页面 PNG，便于验证留白处自动裁切。"""

    image = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)
    for y0, y1 in text_bands:
        for y in range(y0, y1, 14):
            draw.rectangle((40, y, width - 40, min(y + 6, y1)), fill=(25, 25, 25))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _http_error(code: int, message: str = "upstream failure") -> urllib.error.HTTPError:
    body = json.dumps({"error": {"code": code, "message": message}}).encode("utf-8")
    headers = Message()
    headers["x-request-id"] = "req-err-9"
    return urllib.error.HTTPError(
        url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-pro-preview:generateContent",
        code=code,
        msg="error",
        hdrs=headers,
        fp=io.BytesIO(body),
    )


class GeminiConfigTests(unittest.TestCase):
    def test_requires_gemini_key_and_hides_secret_from_repr(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ModelConfigurationError, "GEMINI_API_KEY"):
                GeminiConfig.from_environment()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "AQ.secret-key-value"}, clear=True):
            client = client_from_environment()
            self.assertIsInstance(client, GeminiClient)
            assert isinstance(client, GeminiClient)
            self.assertEqual("gemini", client.provider)
            self.assertNotIn("AQ.secret-key-value", repr(client.config))

    def test_custom_base_url_never_falls_back_to_official_key(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "official-secret",
                "YUSHU_GEMINI_BASE_URL": "https://proxy.example/v1beta",
            },
            clear=True,
        ):
            with self.assertRaisesRegex(ModelConfigurationError, "YUSHU_GEMINI_API_KEY"):
                GeminiConfig.from_environment()

        with patch.dict(
            os.environ,
            {
                "YUSHU_GEMINI_API_KEY": "proxy-secret",
                "YUSHU_GEMINI_BASE_URL": "https://proxy.example/v1beta/",
                "YUSHU_GEMINI_MODEL": "models/gemini-3.5-flash",
                "YUSHU_GEMINI_THINKING_LEVEL": "medium",
            },
            clear=True,
        ):
            config = GeminiConfig.from_environment()
            self.assertEqual("https://proxy.example/v1beta", config.base_url)
            self.assertEqual("gemini-3.5-flash", config.model)
            self.assertEqual("medium", config.thinking_level)
            self.assertFalse(config.is_official)


class GeminiClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = GeminiClient(GeminiConfig(api_key="AQ.test-key"))

    def test_translate_places_stable_prefix_first_and_filters_thought_parts(self) -> None:
        expected_payload = {
            "translations": [{"source_block_id": "b1", "translated_text": "市场微观结构。"}],
            "chapter_summary": "本节介绍市场微观结构。",
            "glossary_candidates": [],
            "open_questions": [],
        }
        response = _gemini_ok_response(expected_payload, include_thought=True)
        context_pack = {
            "book": {"id": "book-1", "title": "Market Microstructure"},
            "section": {"id": "sec-1", "title": "1 Intro", "ordinal": 0},
            "translation_contract": "contract",
            "continuity": {
                "outline": [{"title": "1 Intro"}],
                "book_analysis": {"summary": "overview"},
                "current_section_card": None,
                "previous_section_summaries": [],
            },
            "term_decisions": [],
            "blocks": [{"source_block_id": "b1", "source_text": "Market microstructure."}],
        }

        with patch("yushu.gemini_api._open_url", return_value=response) as open_url:
            result = self.client.translate(context_pack)

        request = open_url.call_args.args[0]
        self.assertEqual("AQ.test-key", request.get_header("X-goog-api-key"))
        sent = json.loads(request.data.decode("utf-8"))
        self.assertEqual("application/json", sent["generationConfig"]["responseMimeType"])
        self.assertEqual("LOW", sent["generationConfig"]["thinkingConfig"]["thinkingLevel"])
        parts = sent["contents"][0]["parts"]
        self.assertEqual(2, len(parts))
        self.assertIn("translation_contract", parts[0]["text"])
        self.assertIn("Market microstructure.", parts[1]["text"])

        self.assertEqual(expected_payload, result.payload)
        self.assertEqual(120, result.input_tokens)
        self.assertEqual(120, result.output_tokens)
        self.assertEqual("resp-gemini-001", result.response_id)

    def test_retries_transient_503_and_does_not_retry_400(self) -> None:
        ok = _gemini_ok_response(
            {
                "summary": "s",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
                "term_candidates": [],
            }
        )
        with (
            patch("yushu.gemini_api._open_url", side_effect=[_http_error(503), ok]) as open_url,
            patch("yushu.gemini_api.time.sleep") as sleep,
        ):
            result = self.client.analyse_book({"book": {"title": "Test"}})
        self.assertEqual(2, open_url.call_count)
        self.assertEqual(2, result.attempt_count)
        sleep.assert_called_once_with(2)

        with (
            patch("yushu.gemini_api._open_url", side_effect=_http_error(400)) as open_url,
            patch("yushu.gemini_api.time.sleep") as sleep,
            self.assertRaises(ModelCallError),
        ):
            self.client.analyse_book({"book": {"title": "Test"}})
        self.assertEqual(1, open_url.call_count)
        sleep.assert_not_called()

    def test_extract_pdf_page_converts_normalized_box_2d_to_pdf_crop_bbox(self) -> None:
        vision_response = _gemini_ok_response(
            {
                "blocks": [
                    {"kind": "heading", "level": 1, "text": "3 Information-Based Models"},
                    {
                        "kind": "paragraph",
                        "text": "Price is a martingale with E(p_{t+1} | p_t) = p_t.",
                    },
                    {
                        "kind": "image",
                        "text": "",
                        "alt": "Figure 3.2 price path",
                        "box_2d": [400, 100, 700, 900],
                    },
                    {"kind": "caption", "text": "Figure 3.2 The Time Path of Prices"},
                ]
            }
        )
        with patch("yushu.gemini_api._open_url", return_value=vision_response) as open_url:
            override, result = self.client.extract_pdf_page(
                b"\x89PNG\r\n\x1a\nfake",
                page_number=81,
                width_pt=600.0,
                height_pt=800.0,
            )

        request = open_url.call_args.args[0]
        self.assertIn("gemini-3.8-flash:generateContent", request.full_url)
        self.assertEqual(81, override["page"])
        self.assertEqual("gemini-vision:gemini-3.8-flash", override["source"])
        self.assertEqual(4, len(override["blocks"]))
        image_block = override["blocks"][2]
        self.assertEqual([60.0, 320.0, 540.0, 560.0], image_block["crop_bbox"])
        self.assertEqual("Figure 3.2 price path", image_block["alt"])
        self.assertEqual("gemini-3.8-flash", result.model)

    def test_extract_pdf_page_crops_horizontally_on_recitation_and_remaps_bbox(self) -> None:
        # 800px 高页面在 y=340..420 有 80px 段落留白，应精准切在 y=380（380/800=0.475）附近。
        page_png = _make_page_png(width=400, height=800, text_bands=((80, 340), (420, 700)))
        responses = [
            _gemini_finish_reason_response("RECITATION"),
            _gemini_ok_response(
                {
                    "blocks": [
                        {"kind": "paragraph", "text": "Markets that adjust"},
                    ]
                },
                prompt_tokens=100,
                candidates_tokens=30,
                thoughts_tokens=10,
            ),
            _gemini_ok_response(
                {
                    "blocks": [
                        {"kind": "paragraph", "text": "rapidly to new infor-"},
                        {
                            "kind": "image",
                            "text": "",
                            "alt": "Figure 2.1",
                            "box_2d": [500, 100, 750, 900],
                        },
                    ]
                },
                prompt_tokens=110,
                candidates_tokens=40,
                thoughts_tokens=20,
            ),
        ]
        with patch("yushu.gemini_api._open_url", side_effect=responses) as open_url:
            override, result = self.client.extract_pdf_page(
                page_png,
                page_number=40,
                width_pt=600.0,
                height_pt=800.0,
            )

        self.assertEqual(3, open_url.call_count)
        self.assertEqual("gemini-vision:gemini-3.8-flash:cropped-2", override["source"])
        self.assertEqual(2, len(override["blocks"]))
        self.assertEqual(
            "Markets that adjust rapidly to new infor-",
            override["blocks"][0]["text"],
        )
        # 暗带最后一行在 y=338，留白区间为 [339, 420)，切点 y=379，下半片高 421pt；
        # box_2d ymin=500 -> 379 + 210.5 = 589.5pt，ymax=750 -> 379 + 315.75 = 694.75pt。
        image_block = override["blocks"][1]
        self.assertEqual([60.0, 589.5, 540.0, 694.75], image_block["crop_bbox"])
        self.assertEqual(210, result.input_tokens)
        self.assertEqual(100, result.output_tokens)
        self.assertEqual(3, result.attempt_count)

    def test_extract_pdf_page_splits_recursively_only_failing_subslice(self) -> None:
        page_png = _make_page_png(
            width=400,
            height=800,
            text_bands=((60, 220), (260, 380), (420, 580), (620, 760)),
        )
        responses = [
            _gemini_finish_reason_response("RECITATION"),  # 整页
            _gemini_ok_response(
                {"blocks": [{"kind": "paragraph", "text": "First complete paragraph."}]}
            ),  # 上半片成功
            _gemini_finish_reason_response("RECITATION"),  # 下半片再次 RECITATION
            _gemini_ok_response(
                {"blocks": [{"kind": "paragraph", "text": "Second para-"}]}
            ),  # 下半片的上半部分
            _gemini_ok_response(
                {"blocks": [{"kind": "paragraph", "text": "graph continues here."}]}
            ),  # 下半片的下半部分
        ]
        with patch("yushu.gemini_api._open_url", side_effect=responses) as open_url:
            override, _result = self.client.extract_pdf_page(
                page_png,
                page_number=279,
                width_pt=600.0,
                height_pt=800.0,
            )

        self.assertEqual(5, open_url.call_count)
        self.assertEqual("gemini-vision:gemini-3.8-flash:cropped-3", override["source"])
        self.assertEqual(
            ["First complete paragraph.", "Second paragraph continues here."],
            [block["text"] for block in override["blocks"]],
        )

    def test_extract_pdf_page_does_not_crop_on_non_recitation_or_beyond_depth(self) -> None:
        page_png = _make_page_png()
        with (
            patch(
                "yushu.gemini_api._open_url",
                return_value=_gemini_finish_reason_response("SAFETY"),
            ) as open_url,
            self.assertRaises(ModelCallError) as ctx,
        ):
            self.client.extract_pdf_page(
                page_png,
                page_number=4,
                width_pt=600.0,
                height_pt=800.0,
            )
        self.assertEqual(1, open_url.call_count)
        self.assertEqual("SAFETY", ctx.exception.finish_reason)

        with (
            patch(
                "yushu.gemini_api._open_url",
                return_value=_gemini_finish_reason_response("RECITATION"),
            ) as open_url,
            self.assertRaises(ModelCallError) as ctx2,
        ):
            self.client.extract_pdf_page(
                page_png,
                page_number=4,
                width_pt=600.0,
                height_pt=800.0,
                max_recitation_split_depth=1,
            )
        # 整页 1 次 + 切开后的上半片 1 次即因达到深度上限抛出
        self.assertEqual(2, open_url.call_count)
        self.assertEqual("RECITATION", ctx2.exception.finish_reason)

        with (
            patch(
                "yushu.gemini_api._open_url",
                return_value=_gemini_finish_reason_response("RECITATION"),
            ) as open_url,
            self.assertRaises(ModelCallError) as ctx3,
        ):
            self.client.extract_pdf_page(
                page_png,
                page_number=4,
                width_pt=600.0,
                height_pt=800.0,
                max_recitation_split_depth=5,
                max_recitation_splits=1,
            )
        # 总裁切预算为 1：整页 1 次 + 切开后的上半片 1 次耗尽预算即抛出
        self.assertEqual(2, open_url.call_count)
        self.assertEqual("RECITATION", ctx3.exception.finish_reason)

    def test_cli_extract_pages_writes_page_override_files(self) -> None:
        vision_response = _gemini_ok_response(
            {
                "blocks": [
                    {"kind": "heading", "level": 1, "text": "1 Foundations"},
                    {"kind": "paragraph", "text": "Extracted paragraph from visual review."},
                ]
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf_path = root / "book.pdf"
            pdf_path.write_bytes(make_pdf())
            out_dir = root / "overrides"
            output = io.StringIO()
            with (
                patch.dict(os.environ, {"GEMINI_API_KEY": "AQ.cli-key"}, clear=True),
                patch("yushu.cli.load_env_file"),
                patch("yushu.gemini_api._open_url", return_value=vision_response),
                patch.object(
                    sys,
                    "argv",
                    [
                        "yushu",
                        "extract-pages",
                        str(pdf_path),
                        "--pages",
                        "1",
                        "-o",
                        str(out_dir),
                        "--dpi",
                        "100",
                    ],
                ),
                redirect_stdout(output),
            ):
                main()
            summary = json.loads(output.getvalue())
            self.assertEqual(1, len(summary["pages"]))
            written = out_dir / "p0001.json"
            self.assertTrue(written.is_file())
            saved = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(1, saved["page"])
            self.assertEqual("1 Foundations", saved["blocks"][0]["text"])


if __name__ == "__main__":
    unittest.main()
