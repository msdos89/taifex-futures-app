import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
import streamlit as st
from bs4 import BeautifulSoup


# =========================================================
# 臺灣期貨交易所三大法人估算 App
# 保留已在使用者電腦驗證的資料欄位與計算方式
# =========================================================

TAIPEI_TZ = ZoneInfo("Asia/Taipei")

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
CONTRACTS = {1: "大台", 4: "小台", 5: "微台"}
DEALERS = ["自營商", "投信", "外資"]

session = requests.Session()
session.headers.update(HEADERS)


def taipei_today():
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
        response = session.get(
            url,
            params=params,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        response.encoding = "utf-8"
        return response.text
    except requests.exceptions.RequestException as exc:
        raise ConnectionError(f"期交所連線失敗：{exc}") from exc


def get_report_date(soup):
    text = soup.get_text(" ", strip=True)
    matches = re.findall(
        r"日期\s*[:：]?\s*(\d{4}/\d{1,2}/\d{1,2})",
        text,
    )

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

            if len(cells) < (9 if night else 15):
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

                field_data = {
                    "night_net": to_number(numbers[4])
                }
            else:
                if len(numbers) < 12:
                    raise ValueError("日盤欄位不足")

                field_data = {
                    "trade_net": to_number(numbers[4]),
                    "open_interest_net": to_number(numbers[10]),
                }

            result.setdefault(current_serial, {})
            result[current_serial][dealer] = field_data

        except (ValueError, IndexError) as exc:
            raise ValueError(
                f"{CONTRACTS[current_serial]} {dealer} 資料解析失敗：{exc}"
            ) from exc

    return result, report_date


def check_data(data, field):
    for serial, name in CONTRACTS.items():
        if serial not in data:
            raise ValueError(f"查無{name}資料（序號{serial}）")

        for dealer in DEALERS:
            if dealer not in data[serial]:
                raise ValueError(f"{name}缺少{dealer}資料")

            if field not in data[serial][dealer]:
                raise ValueError(f"{name}{dealer}缺少指定資料欄位")


def sum_dealers(data, serial, field):
    return sum(data[serial][dealer][field] for dealer in DEALERS)


def get_day_data(target_date):
    html = get_html(URL_DAY, target_date)
    data, _ = parse_table(
        html,
        night=False,
        expected_date=target_date,
    )
    return data


def get_previous_trading_data():
    today = taipei_today()

    for days_back in range(1, 31):
        search_date = today - timedelta(days=days_back)

        try:
            data = get_day_data(search_date)
            check_data(data, "open_interest_net")
            return data, search_date
        except ConnectionError:
            raise
        except ValueError:
            continue

    raise ValueError(
        "最近30天找不到完整交易日資料，請確認期交所網站及資料公布狀況。"
    )


def get_night_data():
    today = taipei_today()
    html = get_html(URL_NIGHT, today)
    data, report_date = parse_table(
        html,
        night=True,
        expected_date=today,
    )
    check_data(data, "night_net")
    return data, report_date


def get_today_data():
    today = taipei_today()
    data = get_day_data(today)
    return data, today


def calculate_pre_market():
    night_data, night_date = get_night_data()
    previous_data, previous_date = get_previous_trading_data()

    big = (
        sum_dealers(previous_data, 1, "open_interest_net")
        + sum_dealers(night_data, 1, "night_net")
    )
    small = (
        sum_dealers(previous_data, 4, "open_interest_net")
        + sum_dealers(night_data, 4, "night_net")
    )
    mini = (
        sum_dealers(previous_data, 5, "open_interest_net")
        + sum_dealers(night_data, 5, "night_net")
    )
    equivalent = big + small / 4 + mini / 20

    return {
        "title": "盤前估算",
        "big": big,
        "small": small,
        "mini": mini,
        "equivalent": equivalent,
        "data_date": night_date,
        "previous_date": previous_date,
    }


def calculate_day_estimate():
    today_data, today_date = get_today_data()
    check_data(today_data, "trade_net")
    previous_data, previous_date = get_previous_trading_data()

    big = (
        sum_dealers(previous_data, 1, "open_interest_net")
        + sum_dealers(today_data, 1, "trade_net")
    )
    small = (
        sum_dealers(previous_data, 4, "open_interest_net")
        + sum_dealers(today_data, 4, "trade_net")
    )
    mini = (
        sum_dealers(previous_data, 5, "open_interest_net")
        + sum_dealers(today_data, 5, "trade_net")
    )
    equivalent = big + small / 4 + mini / 20

    return {
        "title": "日盤估算",
        "big": big,
        "small": small,
        "mini": mini,
        "equivalent": equivalent,
        "data_date": today_date,
        "previous_date": previous_date,
    }


def calculate_day_actual():
    today_data, today_date = get_today_data()
    check_data(today_data, "open_interest_net")

    big = sum_dealers(today_data, 1, "open_interest_net")
    small = sum_dealers(today_data, 4, "open_interest_net")
    mini = sum_dealers(today_data, 5, "open_interest_net")
    equivalent = big + small / 4 + mini / 20

    return {
        "title": "日盤實際",
        "big": big,
        "small": small,
        "mini": mini,
        "equivalent": equivalent,
        "data_date": today_date,
        "previous_date": None,
    }


def show_result(result):
    st.success(f"{result['title']}完成")

    st.caption(
        f"資料日期：{result['data_date'].strftime('%Y/%m/%d')}"
    )
    if result["previous_date"] is not None:
        st.caption(
            "前一交易日："
            f"{result['previous_date'].strftime('%Y/%m/%d')}"
        )

    st.subheader("估算結果")

    c1, c2 = st.columns(2)
    c1.metric("大台", f"{result['big']:,.0f}")
    c2.metric("小台", f"{result['small']:,.0f}")

    c3, c4 = st.columns(2)
    c3.metric("微台", f"{result['mini']:,.0f}")
    c4.metric("約當", f"{result['equivalent']:,.2f}")

    st.caption(
        "約當 = 大台 + 小台 ÷ 4 + 微台 ÷ 20"
    )


# =========================================================
# Streamlit 手機操作介面
# =========================================================

st.set_page_config(
    page_title="期交所三大法人估算",
    page_icon="📈",
    layout="centered",
)

st.title("📈 三大法人估算")
st.caption("臺灣期貨交易所｜大台・小台・微台")

now_tw = datetime.now(TAIPEI_TZ)
st.write(f"台灣時間：{now_tw.strftime('%Y/%m/%d %H:%M:%S')}")

st.divider()

st.subheader("請選擇查詢功能")

if st.button("🌙 盤前估算", use_container_width=True):
    try:
        with st.spinner("正在取得夜盤及前一交易日資料..."):
            result = calculate_pre_market()
        show_result(result)
    except Exception as exc:
        st.error(f"資料取得失敗：{exc}")
        st.info("請確認期交所資料是否已公布，稍後可重新查詢。")

if st.button("☀️ 日盤估算", use_container_width=True):
    try:
        with st.spinner("正在取得當日交易及前一交易日資料..."):
            result = calculate_day_estimate()
        show_result(result)
    except Exception as exc:
        st.error(f"資料取得失敗：{exc}")
        st.info("請確認日盤交易資料是否已公布，稍後可重新查詢。")

if st.button("📊 日盤實際", use_container_width=True):
    try:
        with st.spinner("正在取得當日未平倉資料..."):
            result = calculate_day_actual()
        show_result(result)
    except Exception as exc:
        st.error(f"資料取得失敗：{exc}")
        st.info("請確認日盤未平倉資料是否已公布，稍後可重新查詢。")

st.divider()
st.caption(
    "資料來源：臺灣期貨交易所。"
    "本工具依指定公式計算，資料更新時間以期交所公告為準。"
)
