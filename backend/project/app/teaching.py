"""教学内容：课程正文 + 小测验。

内容放在代码里而不是数据库：改课程走 PR、能 review，也不用写数据迁移。
数据库只记每个牌手的完成情况（`LessonProgress`）。

课程面向完全没打过桥牌的人：先认识牌桌，再叫牌、打牌，最后讲计分。
每课结尾有两三道选择题，答完会解释为什么。
"""

from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True)
class Choice:
    text: str
    correct: bool = False


@dataclasses.dataclass(frozen=True)
class Question:
    prompt: str
    choices: tuple[Choice, ...]
    explanation: str = ""


@dataclasses.dataclass(frozen=True)
class Lesson:
    slug: str
    title: str
    summary: str
    minutes: int
    body: str
    questions: tuple[Question, ...]


@dataclasses.dataclass(frozen=True)
class QuestionFeedback:
    question: Question
    chosen: Choice | None
    correct_choice: Choice
    is_correct: bool


@dataclasses.dataclass(frozen=True)
class QuizResult:
    feedbacks: tuple[QuestionFeedback, ...]
    correct: int
    total: int
    percent: int


LESSONS: tuple[Lesson, ...] = (
    Lesson(
        slug="table",
        title="第一课：认识牌桌",
        summary="一副牌、四个人、两对搭档；每人 13 张，打 13 墩。",
        minutes=5,
        body="""
<p>桥牌用一副去掉大小王的扑克牌：52 张，四种花色，每种 13 张。</p>
<ul>
  <li>四个人坐四方：<strong>北（N）、东（E）、南（S）、西（W）</strong>。</li>
  <li><strong>北和南是一对，东和西是一对</strong>。坐在你对面的是搭档，左右两边是对手。</li>
  <li>发牌后每个人 <strong>13 张</strong>。一局牌一共 <strong>13 墩</strong>，每墩四个人各出一张。</li>
  <li>出牌按顺时针方向进行。</li>
</ul>
<p>牌的大小：<strong>A 最大，然后是 K、Q、J、10 … 2</strong>。
花色本身不分大小；只有在<strong>将牌</strong>（王牌）里，花色才起作用。</p>
<p>一局分两个阶段：<strong>先叫牌</strong>（商量打什么定约），<strong>再打牌</strong>（努力拿到定约要求的墩数）。</p>
""",
        questions=(
            Question(
                prompt="一副牌发完后，每个牌手有几张牌？",
                choices=(
                    Choice("10 张"),
                    Choice("13 张", correct=True),
                    Choice("26 张"),
                    Choice("52 张"),
                ),
                explanation="52 张平均发给四个人，每人 13 张，正好打 13 墩。",
            ),
            Question(
                prompt="你的搭档坐在哪里？",
                choices=(
                    Choice("你的左边"),
                    Choice("你的右边"),
                    Choice("你的对面", correct=True),
                    Choice("随便坐"),
                ),
                explanation="北南一对、东西一对，所以搭档永远坐在对面。",
            ),
        ),
    ),
    Lesson(
        slug="bidding",
        title="第二课：叫牌入门",
        summary="叫牌是商量“打什么定约”；定约 = 将牌 + 需要拿到的墩数。",
        minutes=8,
        body="""
<p>叫牌的目的，是决定这一局由哪一方来做庄、打什么将牌、需要拿多少墩。</p>
<p>一个叫品由两部分组成：<strong>阶数（1–7）</strong> 和 <strong>将牌</strong>（♠ ♥ ♦ ♣ 或“无将 NT”）。</p>
<ul>
  <li><strong>1 阶</strong>定约要求拿 <strong>7 墩</strong>（6 墩是底数，再加 1）。</li>
  <li><strong>3NT</strong> 要求拿 <strong>9 墩</strong>；<strong>6 阶</strong>叫小满贯，<strong>7 阶</strong>叫大满贯。</li>
  <li>叫牌时，后叫的人必须叫得比前面高；也可以叫 <strong>Pass（不叫）</strong>。</li>
  <li>连续三家 Pass 后，最后一个叫品成为定约。</li>
</ul>
<p>定约确定后：</p>
<ul>
  <li><strong>庄家</strong>：先叫出这个定约花色/无将的那一对里的那个人；</li>
  <li><strong>明手</strong>：庄家的搭档，打牌时把牌摊在桌上，由庄家替他出牌；</li>
  <li>另外两个人是防守方。</li>
</ul>
<p>还有 <strong>加倍（X）</strong> 和 <strong>再加倍（XX）</strong>：打成了分数翻倍，打宕了罚分也翻倍。新手先记住“别乱加倍”就够了。</p>
""",
        questions=(
            Question(
                prompt="1NT 定约需要拿几墩？",
                choices=(
                    Choice("6 墩"),
                    Choice("7 墩", correct=True),
                    Choice("9 墩"),
                    Choice("13 墩"),
                ),
                explanation="1 阶定约 = 6 墩底数 + 1 = 7 墩。3NT 才是 9 墩。",
            ),
            Question(
                prompt="谁会成为庄家？",
                choices=(
                    Choice("发牌的人"),
                    Choice("叫牌次数最多的人"),
                    Choice(
                        "先叫出最终定约花色/无将的那一对里的那个人",
                        correct=True,
                    ),
                    Choice("明手"),
                ),
                explanation="庄家是最终定约所属一方中，最先叫出这个定约的人。",
            ),
        ),
    ),
    Lesson(
        slug="play",
        title="第三课：打牌基础",
        summary="首攻、明手摊牌、必须跟花色；赢墩的人下一墩先出。",
        minutes=8,
        body="""
<p>叫牌结束后开始打牌，一共 13 墩。</p>
<ul>
  <li><strong>首攻</strong>：由庄家左手边的防守人打出第一张牌。</li>
  <li><strong>明手摊牌</strong>：庄家的搭档把 13 张牌按花色摊在桌上，之后由庄家替他出牌。</li>
  <li><strong>跟花色</strong>：每一墩的第一个人出什么花色，其他人有这种花色就<strong>必须</strong>跟着出。</li>
  <li>如果没有这种花色，可以<strong>垫一张别的牌</strong>，也可以用<strong>将牌</strong>吃（将吃）。</li>
  <li>一墩里<strong>最大的一张牌赢</strong>；有将牌时，将牌最大。赢的人下一墩先出。</li>
</ul>
<p>新手最容易犯的错：手里还有领出的花色却垫了别的牌。系统会拦住你并提示。</p>
""",
        questions=(
            Question(
                prompt="第一墩由谁先出牌（首攻）？",
                choices=(
                    Choice("庄家"),
                    Choice("明手"),
                    Choice("庄家左手边的防守人", correct=True),
                    Choice("发牌人"),
                ),
                explanation="首攻永远是庄家左手边的对手，这样庄家是最后一个看到首攻的人。",
            ),
            Question(
                prompt="别人领出的花色你手里没有，怎么办？",
                choices=(
                    Choice("必须出将牌"),
                    Choice("可以出任意一张牌（垫牌或将吃）", correct=True),
                    Choice("这一墩直接认输"),
                    Choice("重新发牌"),
                ),
                explanation="没有领出花色时没有跟牌义务，可以垫牌，也可以用将牌吃。",
            ),
        ),
    ),
    Lesson(
        slug="scoring",
        title="第四课：计分与复式",
        summary="部分定约、成局、满贯；复式比赛让同一副牌被多桌重复打。",
        minutes=6,
        body="""
<p>同样拿 9 墩，叫 1NT 和叫 3NT 得分完全不同：</p>
<ul>
  <li><strong>部分定约</strong>：1–2 阶（如 2♠、2NT）。</li>
  <li><strong>成局</strong>：3NT、4♥/4♠、5♣/5♦。打成有额外奖励，是比赛里的主要目标。</li>
  <li><strong>满贯</strong>：6 阶、7 阶，奖励更高，但风险也大。</li>
</ul>
<p><strong>复式比赛</strong>：同一副牌会在不同牌桌被不同的牌手重复打。大家拿到的牌一样，
比较的是“谁把这副牌处理得更好”，而不是“谁运气好抓到好牌”。</p>
<p>本站的公开比赛按 <strong>比赛分（MP）</strong> 排名：每副牌你和别人比，赢的人得高分。
练习桌不计成绩，专门用来熟悉操作。</p>
""",
        questions=(
            Question(
                prompt="下面哪个是成局定约？",
                choices=(
                    Choice("2♠"),
                    Choice("2NT"),
                    Choice("3NT", correct=True),
                    Choice("1♥"),
                ),
                explanation="3NT 需要 9 墩，是成局定约；1–2 阶都是部分定约。",
            ),
            Question(
                prompt="复式比赛为什么要让同一副牌在多桌重复打？",
                choices=(
                    Choice("让大家多打几副，节省时间"),
                    Choice("比较不同牌手对同一副牌的成绩，抵消运气", correct=True),
                    Choice("让牌变得更好"),
                    Choice("随机决定冠军"),
                ),
                explanation="同一副牌比较的是处理水平；运气因素被摊平，成绩更公平。",
            ),
        ),
    ),
)

LESSONS_BY_SLUG = {lesson.slug: lesson for lesson in LESSONS}


def lesson_by_slug(slug: str) -> Lesson | None:
    return LESSONS_BY_SLUG.get(slug)


def next_lesson(slug: str) -> Lesson | None:
    for index, lesson in enumerate(LESSONS):
        if lesson.slug == slug:
            return LESSONS[index + 1] if index + 1 < len(LESSONS) else None
    return None


def grade(lesson: Lesson, answers: dict[int, int | None]) -> QuizResult:
    feedbacks: list[QuestionFeedback] = []
    for index, question in enumerate(lesson.questions):
        chosen_index = answers.get(index)
        chosen = (
            question.choices[chosen_index]
            if chosen_index is not None and 0 <= chosen_index < len(question.choices)
            else None
        )
        correct_choice = next(choice for choice in question.choices if choice.correct)
        feedbacks.append(
            QuestionFeedback(
                question=question,
                chosen=chosen,
                correct_choice=correct_choice,
                is_correct=chosen is not None and chosen.correct,
            )
        )

    total = len(lesson.questions)
    correct = sum(1 for feedback in feedbacks if feedback.is_correct)
    return QuizResult(
        feedbacks=tuple(feedbacks),
        correct=correct,
        total=total,
        percent=round(correct / total * 100) if total else 0,
    )
