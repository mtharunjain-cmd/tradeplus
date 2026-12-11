from database.connection import get_connection, db_transaction, utc_now_iso

COURSES = [
    {
        "id": "beg_market_basics",
        "level": "Beginner",
        "title": "Indian Stock Market Basics (NSE & BSE)",
        "summary": "How exchanges, demat accounts, indices (NIFTY 50, SENSEX), and T+1 settlement work in India.",
        "content": "The National Stock Exchange (NSE) and Bombay Stock Exchange (BSE) are India's primary regulated equity exchanges under SEBI. When you buy a share in CNC (Delivery), it is credited to your Demat account (CDSL/NSDL) on a T+1 settlement cycle.",
        "example": "Buying 10 shares of TCS.NS on Monday at ₹3,800 delivers them to your Demat account by Tuesday.",
        "exercise": "Go to Terminal & Chart, load RELIANCE.NS, and inspect the Groww CNC charge breakdown before placing a 1-share virtual order.",
        "case_study": "NIFTY 50 tracks the 50 largest, most liquid Indian companies across sectors—serving as a benchmark for equity portfolios.",
    },
    {
        "id": "beg_equities_etfs_mf",
        "level": "Beginner",
        "title": "Equity Shares, ETFs & Mutual Funds",
        "summary": "Key differences between individual stocks, exchange-traded funds (ETFs), and AMFI-registered mutual funds.",
        "content": "Equity shares represent ownership in a single company. ETFs (like NIFTYBEES.NS or TATAGOLD.NS) trade live on exchanges like stocks while holding a basket of assets. Mutual Funds are priced once daily at End-of-Day NAV and allow automated SIPs.",
        "example": "Investing ₹5,000/month in a Nifty 50 Index Mutual Fund gives instant diversification across 50 companies.",
        "exercise": "Open the Mutual Funds tab, run a 3-year Historical SIP backtest on scheme 122639, and compare its XIRR.",
        "case_study": "Combining a core Nifty 50 Index fund with 2–3 high-conviction equity picks reduces single-stock concentration risk.",
    },
    {
        "id": "int_fundamental",
        "level": "Intermediate",
        "title": "Fundamental Analysis Essentials",
        "summary": "Evaluating business quality using P/E, P/B, ROE, Debt/Equity, and Operating Margins.",
        "content": "Fundamental analysis measures a company's intrinsic earning power. High Return on Equity (ROE > 15%) paired with low Debt/Equity (< 0.5) and steady operating margins signals durable capital efficiency. Valuation ratios (P/E, P/B) help avoid overpaying.",
        "example": "A company with 30% ROE and 0.05 Debt/Equity can compound profits internally without heavy borrowing.",
        "exercise": "Open the Stock Screener tab and run the 'Quality Companies' and 'Value Candidates' prebuilt screens.",
        "case_study": "Low-debt FMCG and IT leaders historically preserved capital better during interest-rate hike cycles.",
    },
    {
        "id": "int_technical",
        "level": "Intermediate",
        "title": "Technical Analysis & Chart Indicators",
        "summary": "Reading candlesticks, volume, SMA/EMA trends, RSI momentum, and MACD crossovers.",
        "content": "Technical analysis studies price and volume action. Moving averages (SMA20, EMA50) identify trend direction. RSI(14) measures momentum (>70 overbought, <30 oversold). Always confirm breakouts with above-average volume.",
        "example": "When SMA20 crosses above SMA50 with rising volume, it signals a bullish trend shift.",
        "exercise": "In Terminal & Chart, toggle SMA20, EMA50, and RSI14 on a 6M chart for HDFCBANK.NS.",
        "case_study": "Using RSI < 35 in a long-term uptrend often identifies pullback entries better than chasing extended rallies.",
    },
    {
        "id": "int_portfolio_risk",
        "level": "Intermediate",
        "title": "Portfolio Construction, Risk & Position Sizing",
        "summary": "Managing concentration risk, stop-losses, risk/reward ratios, and drawdown control.",
        "content": "Never risk more than 1–2% of total capital on a single trade. Position sizing = (Account Risk ₹) / (Entry Price - Stop-Loss Price). Diversifying across sectors prevents one industry downturn from wiping out your portfolio.",
        "example": "On a ₹5,00,000 account, 1% risk = ₹5,000. If your stop-loss is ₹50 below entry, buy at most 100 shares.",
        "exercise": "Check your Dashboard's Sector Allocation chart and Top-3 Concentration warning.",
        "case_study": "A 50% drawdown requires a 100% gain just to break even—capital preservation is the #1 rule.",
    },
    {
        "id": "adv_psychology_backtest",
        "level": "Advanced",
        "title": "Trading Psychology & Strategy Backtesting",
        "summary": "Avoiding FOMO, revenge trading, look-ahead bias, and curve-fitting in historical tests.",
        "content": "Disciplined traders log every entry reason in a Trade Journal and test rules objectively before risking capital. Valid backtests must execute on the next bar's open (no look-ahead bias) and include realistic brokerage, STT, and slippage.",
        "example": "A strategy with 45% win rate is still profitable if its Average Win is 2.5x its Average Loss (positive expectancy).",
        "exercise": "Open Backtesting Lab, run SMA Crossover vs RSI Mean Reversion on TCS.NS with Groww charges enabled, and compare Profit Factor.",
        "case_study": "Ignoring transaction costs and slippage can turn a seemingly profitable high-frequency strategy into a net loser.",
    },
    {
        "id": "adv_indian_tax",
        "level": "Advanced",
        "title": "Indian Investment Taxation Basics (STCG, LTCG & Dividends)",
        "summary": "Understanding holding periods, FIFO lot matching, Sec 111A/112A, and dividend taxation.",
        "content": "Under Indian tax law (Finance Act 2024 rules), listed equity & equity MF gains held <= 12 months are Short-Term Capital Gains (STCG, 20% under Sec 111A). Held > 12 months are Long-Term Capital Gains (LTCG, 12.5% under Sec 112A above ₹1.25L annual exemption). Intraday equity is speculative business income taxed at slab rates.",
        "example": "Booking ₹1,50,000 LTCG in a financial year results in ₹25,000 taxable LTCG (after ₹1,25,000 exemption) -> ₹3,125 base tax.",
        "exercise": "Visit the Tax Centre tab, select FY 2026-27, and inspect how your virtual trades are classified via FIFO.",
        "case_study": "Tax-loss harvesting—booking short-term losses before March 31—can legally offset realized capital gains in the same FY.",
    },
]

QUIZZES = {
    "quiz_beginner": {
        "id": "quiz_beginner",
        "title": "Beginner Certification Quiz",
        "level": "Beginner",
        "pass_score": 2,
        "questions": [
            {"q": "What is the current equity delivery settlement cycle on NSE/BSE?", "options": ["T+0 only", "T+1", "T+3", "T+5"], "answer": 1},
            {"q": "How is a Mutual Fund priced for daily transactions?", "options": ["Live tick-by-tick orderbook", "End-of-Day NAV", "Weekly auction", "Fixed ₹10"], "answer": 1},
            {"q": "Which product code is used for Delivery equity investing?", "options": ["MIS", "CNC", "NRML", "BO"], "answer": 1},
        ],
    },
    "quiz_intermediate": {
        "id": "quiz_intermediate",
        "title": "Intermediate Analysis & Risk Quiz",
        "level": "Intermediate",
        "pass_score": 2,
        "questions": [
            {"q": "An RSI(14) reading above 70 is classically interpreted as:", "options": ["Oversold", "Overbought", "Zero volatility", "Delisted"], "answer": 1},
            {"q": "If a portfolio suffers a 50% drawdown, what gain is needed to break even?", "options": ["50%", "75%", "100%", "150%"], "answer": 2},
            {"q": "Which metric measures profit generated per rupee of shareholders' equity?", "options": ["P/E", "ROE", "Debt/Equity", "ATR"], "answer": 1},
        ],
    },
    "quiz_advanced": {
        "id": "quiz_advanced",
        "title": "Advanced Backtesting & Indian Tax Quiz",
        "level": "Advanced",
        "pass_score": 2,
        "questions": [
            {"q": "Why should a backtest execute bar-i close signals on bar-(i+1) Open?", "options": ["To increase returns", "To prevent look-ahead bias", "To skip brokerage", "To double volume"], "answer": 1},
            {"q": "Under Finance Act 2024 (Sec 112A), what is the annual LTCG exemption on listed equity?", "options": ["₹50,000", "₹1,00,000", "₹1,25,000", "₹2,50,000"], "answer": 2},
            {"q": "How are Intraday (MIS) equity profits classified for Indian income tax?", "options": ["LTCG", "STCG", "Speculative Business Income", "Tax-free"], "answer": 2},
        ],
    },
}

GLOSSARY = [
    {"term": "CNC (Cash & Carry)", "definition": "Delivery equity product where shares are paid in full and held in your Demat account."},
    {"term": "MIS (Margin Intraday Square-off)", "definition": "Intraday product where positions are opened and closed within the same trading session."},
    {"term": "XIRR", "definition": "Extended Internal Rate of Return—annualized return accounting for irregular dates and cash flows (deposits/SIPs)."},
    {"term": "STT (Securities Transaction Tax)", "definition": "Statutory Indian government tax levied on NSE/BSE equity purchases and sales."},
    {"term": "FIFO (First-In, First-Out)", "definition": "Mandatory Indian tax accounting method where the earliest purchased shares are assumed sold first."},
    {"term": "Max Drawdown", "definition": "Largest peak-to-trough percentage decline in portfolio equity over a period."},
    {"term": "Profit Factor", "definition": "Gross winning trade profits divided by gross losing trade losses (>1.0 indicates net profitability)."},
    {"term": "Look-Ahead Bias", "definition": "Backtesting flaw caused by accidentally using future price data not yet available at decision time."},
]

def get_learning_overview(user_id=1, db_path=None):
    conn = get_connection(db_path)
    try:
        completed = {r["lesson_id"] for r in conn.execute("SELECT lesson_id FROM learning_progress WHERE user_id=?", (user_id,)).fetchall()}
        attempts = [dict(r) for r in conn.execute("SELECT * FROM quiz_attempts WHERE user_id=? ORDER BY id DESC LIMIT 30", (user_id,)).fetchall()]
    finally:
        conn.close()

    courses_out = []
    for c in COURSES:
        item = dict(c)
        item["completed"] = c["id"] in completed
        courses_out.append(item)

    passed_quizzes = {a["quiz_id"] for a in attempts if a["passed"]}
    badges = []
    if len(completed) >= 2:
        badges.append({"id": "badge_starter", "name": "Market Explorer", "desc": "Completed 2+ lessons"})
    if len(completed) == len(COURSES):
        badges.append({"id": "badge_scholar", "name": "Academy Graduate", "desc": "Completed all 7 lessons"})
    for qid in passed_quizzes:
        qmeta = QUIZZES.get(qid)
        if qmeta:
            badges.append({"id": f"badge_{qid}", "name": f"{qmeta['level']} Certified", "desc": f"Passed {qmeta['title']}"})

    pct = round((len(completed) / len(COURSES)) * 100.0, 1) if COURSES else 0.0
    return {
        "ok": True,
        "courses": courses_out,
        "quizzes": QUIZZES,
        "glossary": GLOSSARY,
        "progress": {
            "completed_count": len(completed),
            "total_lessons": len(COURSES),
            "completion_pct": pct,
            "passed_quizzes": list(passed_quizzes),
            "recent_attempts": attempts[:10],
        },
        "badges": badges,
        "disclaimer": "Educational content only. Not personalized investment advice or SEBI-registered recommendations.",
    }

def mark_lesson_complete(lesson_id, user_id=1, db_path=None):
    valid_ids = {c["id"] for c in COURSES}
    if lesson_id not in valid_ids:
        return False, "Unknown lesson ID."
    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO learning_progress (user_id, lesson_id, completed_at) VALUES (?, ?, ?)",
            (user_id, lesson_id, utc_now_iso()),
        )
    return True, "Lesson marked as completed!"

def submit_quiz(quiz_id, answers, user_id=1, db_path=None):
    quiz = QUIZZES.get(quiz_id)
    if not quiz:
        return {"ok": False, "msg": "Unknown quiz ID."}
    questions = quiz["questions"]
    score = 0
    for i, q in enumerate(questions):
        try:
            if int(answers[i]) == q["answer"]:
                score += 1
        except Exception:
            pass
    total = len(questions)
    passed = 1 if score >= quiz["pass_score"] else 0
    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO quiz_attempts (user_id, quiz_id, score, total, passed, attempted_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, quiz_id, score, total, passed, utc_now_iso()),
        )
    return {
        "ok": True,
        "quiz_id": quiz_id,
        "score": score,
        "total": total,
        "passed": bool(passed),
        "msg": f"Quiz Passed! Score: {score}/{total}" if passed else f"Score: {score}/{total}. Need {quiz['pass_score']}/{total} to pass.",
    }
