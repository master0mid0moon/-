import requests
import re
import datetime

# === 工具函数 ===
def tri(x, m, w):
    """三角函数标准化"""
    return max(0, min(1, 1 - abs(x - m) / w))

def clamp(x, min_val, max_val):
    return max(min_val, min(x, max_val))

# === METAR 数据获取 ===
def get_metar():
    url = "https://tgftp.nws.noaa.gov/data/observations/metar/stations/LFSB.TXT"
    response = requests.get(url)
    if response.status_code == 200:
        return response.text.strip()
    else:
        raise Exception("无法获取METAR数据，状态码: {}".format(response.status_code))

# === METAR 解析 ===
def parse_metar(metar_text):
    data = {}
    # 风速
    wind_match = re.search(r'(\d{3})(\d{2})KT', metar_text)
    if wind_match:
        data["wind_dir"] = int(wind_match.group(1))
        data["wind"] = int(wind_match.group(2))

    # 能见度
    vis_match = re.search(r' (\d{4}) ', metar_text)
    if vis_match:
        vis = int(vis_match.group(1))
        data["visibility"] = 10 if vis == 9999 else vis / 1000

    # 云量（简化映射）
    if "FEW" in metar_text:
        data["cloud_low"] = 20
    elif "SCT" in metar_text:
        data["cloud_mid"] = 40
    elif "BKN" in metar_text:
        data["cloud_mid"] = 70
    elif "OVC" in metar_text:
        data["cloud_high"] = 90
        data["cloud_total"] = 100  # OVC 表示全阴
    else:
        data["cloud_high"] = 0
        data["cloud_total"] = 0

    # 温度/露点
    temp_match = re.search(r' (\d{2})/(\d{2}) ', metar_text)
    if temp_match:
        data["temperature"] = int(temp_match.group(1))
        data["dewpoint"] = int(temp_match.group(2))

    # 气压
    qnh_match = re.search(r'Q(\d{4})', metar_text)
    if qnh_match:
        data["pressure"] = int(qnh_match.group(1))

    # 是否有降雨标记
    if "RA" in metar_text or "SHRA" in metar_text:
        data["rain"] = True
    else:
        data["rain"] = False

    return data

# === 晚霞评分（增强版） ===
def sunset_score(weather):
    # 云量评分
    s_high = tri(weather.get("cloud_high", 50), 50, 40)
    s_mid  = tri(weather.get("cloud_mid", 40), 40, 35)
    s_low  = 1 - tri(weather.get("cloud_low", 20), 20, 25)

    # 总云量压制（模拟 OVC）
    total_cloud = weather.get("cloud_total", 0)
    if total_cloud >= 90:
        factor = clamp(0.6 - 0.1 * ((total_cloud - 90) / 10), 0.5, 0.6)
        s_high *= factor
        s_mid  *= factor
        s_low  *= factor

    # 降雨修正
    if weather.get("rain", False):
        s_high *= 0.5
        s_mid  *= 0.5
        s_low  *= 0.5

    # 降水概率（METAR里没有，默认0）
    s_precip = 1.0

    # 能见度
    vis = weather.get("visibility", 10)
    s_vis = clamp((vis - 5) / 10, 0, 1)

    # 风速
    wind = weather.get("wind", 5)
    s_wind = tri(wind, 4, 4)

    # 气溶胶（暂无数据，默认0.6）
    s_aod = 0.6

    # 权重
    score = 100 * (
        0.35 * s_high +
        0.25 * s_mid +
        0.15 * s_low +
        0.10 * s_precip +
        0.07 * s_vis +
        0.08 * s_wind +
        0.00 * s_aod
    )

    # 等级标签
    if score >= 85:
        label = "🔥 Fire"
    elif score >= 70:
        label = "Great"
    elif score >= 55:
        label = "Good"
    elif score >= 40:
        label = "Fair"
    else:
        label = "Poor"

    return round(score, 1), label

# === 主程序 ===
if __name__ == "__main__":
    metar_text = get_metar()
    print("原始METAR数据:\n", metar_text)

    weather = parse_metar(metar_text)
    print("解析后的天气数据:", weather)

    score, label = sunset_score(weather)
    print(f"晚霞评分: {score} / 100 → {label}")
