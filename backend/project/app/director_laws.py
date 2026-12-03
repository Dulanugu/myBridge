"""判罚模板：把规则条文、默认比分和理由文案绑在一起。

裁判改分时最常做的是那几种判罚（没有结果、某方受益、双方都有责任……）。
让裁判从模板里选，比让他自己记「第 12 条第 C2 款该给 60%」可靠得多；
条文编号也会跟着写进操作日志，事后能对得上。

注意：`ScoreAdjustment` 用「南北 / 东西各占多少」表示一笔人工判分，两者必须
加起来是 100。桥牌规则里的 A+（双方各 60%）在模型里记作「无责任方 60、
有责任方 40」，所以模板按这个约定写。
"""

from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True)
class LawTemplate:
    key: str
    law: str
    label: str
    ns_percent: float
    ew_percent: float
    reason: str

    @property
    def summary(self) -> str:
        return f"{self.law} {self.label}（南北 {self.ns_percent:g}% / 东西 {self.ew_percent:g}%）"


TEMPLATES: tuple[LawTemplate, ...] = (
    LawTemplate(
        key="no_result_ns",
        law="12A2",
        label="这副牌打不完，南北无责任",
        ns_percent=60,
        ew_percent=40,
        reason="第 12 条 A2：无法取得结果，南北无责任，判给平均加。",
    ),
    LawTemplate(
        key="no_result_ew",
        law="12A2",
        label="这副牌打不完，东西无责任",
        ns_percent=40,
        ew_percent=60,
        reason="第 12 条 A2：无法取得结果，东西无责任，判给平均加。",
    ),
    LawTemplate(
        key="no_result_neither",
        law="12A2",
        label="这副牌打不完，双方都无责任",
        ns_percent=50,
        ew_percent=50,
        reason="第 12 条 A2：无法取得结果，双方均无责任，判给平均分。",
    ),
    LawTemplate(
        key="both_at_fault",
        law="12C2",
        label="双方都有责任",
        ns_percent=50,
        ew_percent=50,
        reason="第 12 条 C2：双方均有责任，判给平均分。",
    ),
    LawTemplate(
        key="cancelled_board",
        law="12C1",
        label="作废这一副，双方各得平均分",
        ns_percent=50,
        ew_percent=50,
        reason="第 12 条 C1：这一副作废，双方各得平均分。",
    ),
    LawTemplate(
        key="unauthorized_information_ns",
        law="16B",
        label="东西利用了不当信息，南北受益",
        ns_percent=60,
        ew_percent=40,
        reason="第 16 条 B：东西利用不当信息，判给南北平均加。",
    ),
    LawTemplate(
        key="unauthorized_information_ew",
        law="16B",
        label="南北利用了不当信息，东西受益",
        ns_percent=40,
        ew_percent=60,
        reason="第 16 条 B：南北利用不当信息，判给东西平均加。",
    ),
    LawTemplate(
        key="illegal_play",
        law="23",
        label="违规改变了结果，判给无责任方",
        ns_percent=60,
        ew_percent=40,
        reason="第 23 条：违规改变结果，判给无责任方平均加。",
    ),
    LawTemplate(
        key="late_arrival_ns",
        law="12A2",
        label="南北迟到 / 未到场，东西受益",
        ns_percent=40,
        ew_percent=60,
        reason="第 12 条 A2：南北迟到 / 未能到场，判给东西平均加。",
    ),
    LawTemplate(
        key="custom",
        law="",
        label="其他（手动填百分比和理由）",
        ns_percent=60,
        ew_percent=40,
        reason="",
    ),
)

TEMPLATES_BY_KEY = {template.key: template for template in TEMPLATES}

# What a director gets when they don't pick a template -- the old default.
DEFAULT_TEMPLATE_KEY = "no_result_neither"

TEMPLATE_CHOICES = [(template.key, template.summary) for template in TEMPLATES]


def template_by_key(key: str | None) -> LawTemplate | None:
    if not key:
        return None
    return TEMPLATES_BY_KEY.get(key)
