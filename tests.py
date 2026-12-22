# -*- coding: utf-8 -*-
"""wxauto 单元测试：覆盖白名单防串发、群 @我 判定、人设隔离、顶栏去噪与去重冷却。"""

import unittest

from llm_client import clean_reply_text
from rules import ReplyGuard, RuleEngine
from wx_vision import Layout, extract_chat_title


def _sample_cfg():
    return {
        "bot": {"my_names": ["小明", "明明"]},
        "default_prompt": "默认人设：日常随和口吻",
        "friends": {
            "好友A": {"enabled": True, "prompt": "专属人设：对好友A温柔耐心"},
            "张三": {"enabled": True, "prompt": ""},
            "停用好友": {"enabled": False, "prompt": "不应命中"},
        },
        "groups": {
            "周末球友群": {
                "enabled": True,
                "mode": "mention_only",
                "extra_triggers": ["呼叫小明"],
                "prompt": "群专属人设：简短幽默接梗",
            },
            "全回测试群": {
                "enabled": True,
                "mode": "all",
                "extra_triggers": [],
                "prompt": "",
            },
        },
        "blacklist": ["微信团队", "文件传输助手", "公众号"],
    }


class TestRules(unittest.TestCase):
    def setUp(self):
        self.engine = RuleEngine(_sample_cfg())

    def test_friend_strict_and_no_cross_match(self):
        m = self.engine.match_header("好友A")
        self.assertIsNotNone(m)
        self.assertEqual(m.kind, "friend")
        self.assertEqual(m.name, "好友A")
        # 专属人设完全覆盖默认人设，不串台
        self.assertEqual(m.prompt, "专属人设：对好友A温柔耐心")
        self.assertNotIn("默认人设", m.prompt)

        # 未填专属人设时使用默认人设
        m2 = self.engine.match_header("张三")
        self.assertIsNotNone(m2)
        self.assertEqual(m2.prompt, "默认人设：日常随和口吻")

        # 严防短名越配长名
        self.assertIsNone(self.engine.match_header("张三丰"))
        self.assertIsNone(self.engine.match_sidebar_item("张三丰 晚上吃饭吗"))
        self.assertIsNotNone(self.engine.match_sidebar_item("3张三 晚上吃饭吗"))

        # 停用好友与黑名单不命中
        self.assertIsNone(self.engine.match_header("停用好友"))
        self.assertIsNone(self.engine.match_header("微信团队"))

    def test_group_whitelist_and_firewall(self):
        # 群人数变化不影响匹配
        g1 = self.engine.match_header("周末球友群(12)")
        g2 = self.engine.match_header("周末球友群 (15)")
        self.assertIsNotNone(g1)
        self.assertIsNotNone(g2)
        self.assertEqual(g1.kind, "group")
        self.assertEqual(g1.mode, "mention_only")
        self.assertEqual(g1.prompt, "群专属人设：简短幽默接梗")

        # 未加白名单的群一律拦截
        self.assertIsNone(self.engine.match_header("别的群(25)"))
        self.assertIsNone(self.engine.match_header("张三工作群"))
        self.assertIsNone(self.engine.match_sidebar_item("张三(5) 哈喽"))

        # 左栏群匹配
        sb = self.engine.match_sidebar_item("2周末球友群 队友：出来玩")
        self.assertIsNotNone(sb)
        self.assertEqual(sb.name, "周末球友群")

    def test_group_mention_only_vs_all(self):
        g_mention = self.engine.match_header("周末球友群(12)")
        self.assertIsNotNone(g_mention)

        # 各种 @我 格式均命中
        self.assertTrue(self.engine.should_reply(g_mention, ["@小明 晚上吃啥"])[0])
        self.assertTrue(self.engine.should_reply(g_mention, ["＠ 小明 出来"])[0])
        self.assertTrue(self.engine.should_reply(g_mention, ["队友\n@明明\u2005在吗"])[0])
        self.assertTrue(self.engine.should_reply(g_mention, ["呼叫小明 速来"])[0])

        # 普通闲聊（哪怕提到名字但没 @ 且不是 extra_triggers）不触发
        self.assertFalse(self.engine.should_reply(g_mention, ["小明今天去哪了"])[0])
        self.assertFalse(self.engine.should_reply(g_mention, ["哈哈哈笑死我了"])[0])

        # mode=all 的群每条都回
        g_all = self.engine.match_header("全回测试群(4)")
        self.assertTrue(self.engine.should_reply(g_all, ["随便发一句"])[0])

    def test_header_noise_filtering(self):
        layout = Layout(sidebar_w=80, chat_start_x=380, titlebar_h=40, header_h=100, input_h=180, width=1080, height=810)
        fake_ocr = [
            ([[410, 55], [460, 55], [460, 82], [410, 82]], "好友B", 0.99),
            ([[475, 58], [490, 58], [490, 80], [475, 80]], "?", 0.72),
            ([[980, 55], [1010, 55], [1010, 80], [980, 80]], "…", 0.95),
        ]
        self.assertEqual(extract_chat_title(fake_ocr, layout), "好友B")

    def test_reply_guard_and_cleaner(self):
        guard = ReplyGuard()
        self.assertFalse(guard.is_duplicate("好友A", ["在吗"]))
        guard.mark_seen("好友A", ["在吗"], replied=True)
        self.assertTrue(guard.is_duplicate("好友A", ["在吗"]))
        self.assertFalse(guard.is_duplicate("好友A", ["在吗", "回我一下"]))
        self.assertTrue(guard.in_cooldown("好友A", 5.0))

        self.assertEqual(clean_reply_text("<think>先想一下</think>**行啊**"), "行啊")
        self.assertEqual(clean_reply_text("“马上到”"), "马上到")


if __name__ == "__main__":
    unittest.main(verbosity=2)
