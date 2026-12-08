from datetime import datetime, timedelta, timezone
import re
from bs4 import BeautifulSoup
import requests
import streamlit as st

# =========================================================
# 臺灣期貨交易所三大法人資料估算程式（Streamlit 版）
# 1. 盤前估算
# 2. 日盤估算
# 3. 日盤實際
# =========================================================

URL_DAY = "https://www.taifex.com.tw/cht/3/futContractsDate"
URL_NIGHT = "https://www.taifex.com.tw/cht/3/futContractsDateAh"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.taifex.com.tw/cht/index",
}

TIMEOUT = 30
TAIPEI_TZ = timezone(timedelta(hours=8))

CONTRACTS = {
    1: "大台",
    4: "小台",
    5: "微台",
}

DEALERS = [
    "自營商",
    "投信",
    "外資",
]

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def get_taipei_today():
    """取得臺灣（UTC+8）今日日期"""
    return datetime.now(TAIPEI_TZ).date()


def to_number(value):
    value = str(value).strip()
    value = value.replace(",", "")
    value = value.replace("－", "-")
    value = value.replace("−", "-")
    value = value.replace("＋", "+")

    if value in ("", "-", "--", "---", "N/A"):
        raise ValueError("數字欄位沒有資料")

    return int(value)


def get_html(url, query_date=None):
    params = {}
    if query_date is not None:
        params["queryDate"] = query_date.strftime("%Y/%m/%d")

    try:
        response = SESSION.get(url, params=params, timeout=TIMEOUT)
        response.raise_for_status()
        response.encoding = "utf-8"
        return response.text
    except requests.exceptions.RequestException as e:
        raise ConnectionError(f"期交所連線失敗：{e}") from e


def get_report_date(soup):
    text = soup.get_text(" ", strip=True)
    matches = re.findall(r"日期\s*[:：]?\s*(\d{4}/\d{1,2}/\d{1,2})", text)
    if not matches:
        raise ValueError("無法確認期交所資料日期")
    return datetime.strptime(matches[-1], "%Y/%m/%d").date()


def parse_table(html, night=False, expected_date=None):
    soup = BeautifulSoup(html, "html.parser")
    report_date = get_report_date(soup)

    if expected_date is not None and report_date != expected_date:
        raise ValueError(
            f"查詢日期不符：要求 {expected_date}，網頁回傳 {report_date}"
        )

    target_table = None
    for table in soup.find_all("table"):
        table_text = table.get_text(" ", strip=True)
        if (
            "臺股期貨" in table_text
            and "自營商" in table_text
            and "投信" in table_text
            and "外資" in table_text
        ):
            target_table = table
            break

    if target_table is None:
        raise ValueError("找不到三大法人資料表，可能尚未公布資料")

    result = {}
    current_serial = None

    for tr in target_table.find_all("tr"):
        cells = [
            cell.get_text(" ", strip=True)
            for cell in tr.find_all(["td", "th"])
        ]
        if not cells:
            continue

        first = cells[0].strip()

        if first.isdigit():
            serial = int(first)
            if serial not in CONTRACTS:
                current_serial = serial
                continue
            if len(cells) < 9:
                continue
            current_serial = serial
            dealer = cells[2].strip()
            numbers = cells[3:]
        elif first in DEALERS:
            dealer = first
            numbers = cells[1:]
        else:
            continue

        if current_serial not in CONTRACTS or dealer not in DEALERS:
            continue

        try:
            if night:
                if len(numbers) < 6:
                    raise ValueError("夜盤欄位不足")
                net_position = to_number(numbers[4])
                field_data = {"night_net": net_position}
            else:
                if len(numbers) < 6:
                    raise ValueError("日盤交易欄位不足")
                trade_net = to_number(numbers[4])

                open_interest_net = None
                if len(numbers) >= 11:
                    try:
                        open_interest_net = to_number(numbers[10])
                    except ValueError:
                        open_interest_net = None

                field_data = {
                    "trade_net": trade_net,
                    "open_interest_net": open_interest_net,
                }

            result.setdefault(current_serial, {})[dealer] = field_data
        except (ValueError, IndexError) as e:
            raise ValueError(
                f"{CONTRACTS[current_serial]} {dealer} 資料解析失敗：{e}"
            ) from e

    return result, report_date


def check_data(data, field):
    for serial, name in CONTRACTS.items():
        if serial not in data:
            raise ValueError(f"查無{name}資料（序號{serial}）")
        for dealer in DEALERS:
            if dealer not in data[serial]:
                raise ValueError(f"{name}缺少{dealer}資料")
            if field not in data[serial][dealer] or data[serial][dealer][field] is None:
                raise ValueError(f"{name}{dealer}缺少「{field}」資料（可能尚未公布）")


def sum_dealers(data, serial, field):
    return sum(data[serial][dealer][field] for dealer in DEALERS)


def get_day_data(target_date):
    html = get_html(URL_DAY, target_date)
    data, _ = parse_table(html, night=False, expected_date=target_date)
    return data


def get_previous_trading_data(ref_date=None):
    base_date = ref_date or get_taipei_today()

    for days_back in range(1, 31):
        search_date = base_date - timedelta(days=days_back)
        try:
            data = get_day_data(search_date)
            check_data(data, "open_interest_net")
            return data, search_date
        except ConnectionError:
            raise
        except ValueError:
            continue

    raise ValueError("最近30天找不到完整交易日資料，請確認期交所網站及資料公布狀況。")


def get_night_data(target_date=None):
    query_date = target_date or get_taipei_today()
    html = get_html(URL_NIGHT, query_date)
    data, report_date = parse_table(html, night=True, expected_date=query_date)
    check_data(data, "night_net")
    return data, report_date


def get_today_data(target_date=None):
    query_date = target_date or get_taipei_today()
    return get_day_data(query_date), query_date


def calc_equivalent(big, small, mini):
    return big + small / 4 + mini / 20


def run_pre_market():
    today = get_taipei_today()
    pre_data, night_date = get_night_data(today)
    yes_data, prev_date = get_previous_trading_data(today)

    big = sum_dealers(yes_data, 1, "open_interest_net") + sum_dealers(pre_data, 1, "night_net")
    small = sum_dealers(yes_data, 4, "open_interest_net") + sum_dealers(pre_data, 4, "night_net")
    mini = sum_dealers(yes_data, 5, "open_interest_net") + sum_dealers(pre_data, 5, "night_net")
    equ = calc_equivalent(big, small, mini)

    return {
        "title": "盤前估算",
        "big": big,
        "small": small,
        "mini": mini,
        "equ": equ,
        "meta": f"前一交易日未平倉：{prev_date}｜當日夜盤：{night_date}",
    }


def run_day_estimate():
    today = get_taipei_today()
    today_data, day_date = get_today_data(today)
    check_data(today_data, "trade_net")
    yes_data, prev_date = get_previous_trading_data(today)

    big = sum_dealers(yes_data, 1, "open_interest_net") + sum_dealers(today_data, 1, "trade_net")
    small = sum_dealers(yes_data, 4, "open_interest_net") + sum_dealers(today_data, 4, "trade_net")
    mini = sum_dealers(yes_data, 5, "open_interest_net") + sum_dealers(today_data, 5, "trade_net")
    equ = calc_equivalent(big, small, mini)

    return {
        "title": "日盤估算",
        "big": big,
        "small": small,
        "mini": mini,
        "equ": equ,
        "meta": f"前一交易日未平倉：{prev_date}｜當日日盤交易：{day_date}",
    }


def run_day_actual():
    today = get_taipei_today()
    today_data, day_date = get_today_data(today)
    check_data(today_data, "open_interest_net")

    big = sum_dealers(today_data, 1, "open_interest_net")
    small = sum_dealers(today_data, 4, "open_interest_net")
    mini = sum_dealers(today_data, 5, "open_interest_net")
    equ = calc_equivalent(big, small, mini)

    return {
        "title": "日盤實際",
        "big": big,
        "small": small,
        "mini": mini,
        "equ": equ,
        "meta": f"當日日盤未平倉：{day_date}",
    }


@st.cache_data(ttl=120, show_spinner=False)
def cached_calculate(selected_mode: str, taipei_date_str: str):
    if selected_mode == "盤前估算":
        return run_pre_market()
    if selected_mode == "日盤估算":
        return run_day_estimate()
    return run_day_actual()


# =========================================================
# Streamlit 介面
# =========================================================

st.set_page_config(
    page_title="期交所三大法人估算",
    page_icon="📊",
    layout="centered",
)

st.title("📊 期交所三大法人估算")
st.caption(f"查詢基準日（臺北時間）：{get_taipei_today()}")

mode = st.radio(
    "選擇估算模式",
    options=["盤前估算", "日盤估算", "日盤實際"],
    horizontal=True,
)

col_btn1, col_btn2 = st.columns([3, 1])
with col_btn1:
    fetch_clicked = st.button("立即查詢", type="primary", use_container_width=True)
with col_btn2:
    clear_clicked = st.button("重設", use_container_width=True)

if clear_clicked:
    st.session_state.pop("last_result", None)
    st.session_state.pop("last_error", None)
    st.rerun()

if fetch_clicked:
    with st.spinner(f"正在取得並計算「{mode}」資料..."):
        try:
            cached_calculate.clear()
            result = cached_calculate(mode, str(get_taipei_today()))
            st.session_state["last_result"] = result
            st.session_state.pop("last_error", None)
        except Exception as e:
            st.session_state["last_error"] = str(e)

if "last_error" in st.session_state:
    st.error(f"資料取得失敗：{st.session_state['last_error']}")

if "last_result" in st.session_state:
    res = st.session_state["last_result"]
    st.divider()
    st.subheader(f"【{res['title']}】")
    st.caption(res["meta"])

    m1, m2 = st.columns(2)
    with m1:
        st.metric("大台", f"{res['big']:,.2f}")
        st.metric("微台", f"{res['mini']:,.2f}")
    with m2:
        st.metric("小台", f"{res['small']:,.2f}")
        st.metric("約當", f"{res['equ']:,.2f}")
