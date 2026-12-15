#!/usr/bin/env python3
import html
import json
import os
import smtplib
import time
from collections import defaultdict
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

API_URL = 'https://select.pdgzf.com/api/v1.0/app/gzf/house/list'
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, 'state.json')
CONFIG_FILE = os.path.join(BASE_DIR, 'config.json')

try:
    with open(CONFIG_FILE) as f:
        config = json.load(f)
except (OSError, ValueError) as e:
    raise SystemExit('读取配置失败 %s：%s' % (CONFIG_FILE, e))

# for estate in blacklist, no need to get details
estate_blacklist = config['estate_blacklist']
# 只关注该面积（平米）以上的房源，小于此面积的不展示、不算新增
min_area = float(config['min_area'])

room_types = {1: "一室", 2: "一室一厅", 3: "二室", 4: "二室一厅", 5: "二室二厅",
              6: "三室", 7: "三室一厅", 8: "三室二厅", 9: "四室", 10: "五室"}


def log(msg):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), msg, flush=True)


def fetch_houses():
    headers = {
        'Accept': 'application/json, text/plain, */*',
        'Content-Type': 'application/json',
        'Referer': 'https://select.pdgzf.com/houseLists',
        # 接口有 WAF，需浏览器 UA
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120.0 Safari/537.36',
    }
    body = {"where": {"keywords": "", "township": None, "projectId": None,
                      "typeName": None, "rent": None},
            "pageIndex": 0, "pageSize": 1000}
    for attempt in range(3):
        try:
            r = requests.post(API_URL, json=body, headers=headers, timeout=30)
            r.raise_for_status()
            data = r.json()['data']
            if len(data['data']) < data['totalCount']:
                raise RuntimeError('pageSize=1000 装不下全部房源，需要分页')
            return data['data']
        except (requests.RequestException, ValueError, RuntimeError) as e:
            log('获取房源失败（第%d次）：%s' % (attempt + 1, e))
            time.sleep(30 * 2 ** attempt)
    raise RuntimeError('获取房源连续失败')


def is_first_floor(h):
    floor = str(h.get('floorName') or '').rstrip('楼')
    return floor.isdigit() and int(floor) == 1


def start_rent_date(h):
    ms = h.get('emoveInDate')
    return time.strftime('%Y-%m-%d', time.localtime(ms / 1000)) if ms else '-'


def is_old_rent(h):
    """起租日期早于一年前。"""
    if not h.get('emoveInDate'):
        return False
    return h['emoveInDate'] / 1000 < time.time() - 365 * 86400


def build_report(houses):
    """按 所属区域 → 小区 → 户型 → 房源 聚合。"""
    estates = defaultdict(list)
    for h in houses:
        area = h['project'].get('townshipName') or '未知区域'
        estates[(area, h['project']['name'])].append(h)

    by_area = defaultdict(dict)
    for (area, estate), es_houses in estates.items():
        types = defaultdict(list)
        for h in sorted(es_houses, key=lambda h: (h['typeName'] or 0, h['fullName'])):
            types[room_types.get(h['typeName'], '未知户型')].append(h)
        title = '{estate_name}({num})'.format(estate_name=estate, num=len(es_houses))
        by_area[area][title] = {
            type_name: {
                h['fullName']: {'楼层名称：': h['floorName'], '建筑面积：': h['area'],
                                '月租金：': h['rent'], '起租日期：': start_rent_date(h)}
                for h in hs
            } for type_name, hs in types.items()
        }
    return {"房源总数": len(houses), "按区域汇总": by_area}


def area_card(area, estates):
    """单个区域的卡片：区域标题 + 小区 → 户型 → 房源表格。"""
    area_count = sum(len(hs) for types in estates.values() for hs in types.values())
    parts = [
        '<div style="background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;">',
        '<div style="font-size:16px;font-weight:bold;border-left:4px solid #4a90d9;'
        'padding-left:8px;">%s<span style="font-weight:normal;color:#666;'
        'font-size:14px;"> · %d套</span></div>' % (html.escape(area), area_count),
    ]
    for estate, types in estates.items():
        parts.append('<div style="font-weight:bold;color:#374151;margin:12px 0 2px;">%s</div>'
                     % html.escape(estate))
        for type_name, houses in types.items():
            parts.append('<div style="color:#4a90d9;font-size:13px;margin:8px 0 2px;">'
                         '%s（%d套）</div>' % (html.escape(type_name), len(houses)))
            parts.append('<table style="width:100%;border-collapse:collapse;font-size:13px;">'
                         '<tr style="color:#999;font-size:12px;text-align:left;">'
                         '<th style="padding:2px 6px;font-weight:normal;">房源</th>'
                         '<th style="padding:2px 6px;font-weight:normal;">楼层</th>'
                         '<th style="padding:2px 6px;font-weight:normal;text-align:right;">建筑面积</th>'
                         '<th style="padding:2px 6px;font-weight:normal;text-align:right;">月租金</th>'
                         '<th style="padding:2px 6px;font-weight:normal;white-space:nowrap;">起租日期</th>'
                         '</tr>')
            for full_name, d in houses.items():
                short_name = full_name.split('/', 1)[-1]
                rent = d['月租金：']
                rent = '%g 元' % rent if isinstance(rent, (int, float)) else '-'
                parts.append('<tr>'
                             '<td style="padding:3px 6px;border-bottom:1px solid #f0f0f0;">%s</td>'
                             '<td style="padding:3px 6px;border-bottom:1px solid #f0f0f0;'
                             'color:#666;white-space:nowrap;">%s</td>'
                             '<td style="padding:3px 6px;border-bottom:1px solid #f0f0f0;'
                             'text-align:right;white-space:nowrap;">%s m²</td>'
                             '<td style="padding:3px 6px;border-bottom:1px solid #f0f0f0;'
                             'text-align:right;white-space:nowrap;">%s</td>'
                             '<td style="padding:3px 6px;border-bottom:1px solid #f0f0f0;'
                             'color:#666;white-space:nowrap;">%s</td>'
                             '</tr>' % (html.escape(short_name),
                                        html.escape(str(d['楼层名称：'])),
                                        html.escape(str(d['建筑面积：'])),
                                        html.escape(rent),
                                        html.escape(str(d['起租日期：']))))
            parts.append('</table>')
    parts.append('</div>')
    return ''.join(parts)


def card_weight(estates):
    """估算卡片高度，用于两列均衡分配。"""
    weight = 40 + 30 * len(estates)
    for types in estates.values():
        for houses in types.values():
            weight += 30 + 26 * len(houses)
    return weight


def report_to_html(report):
    """每个区域一张卡片，两列连续排布，按卡片高度均衡分配。"""
    columns = [[], []]
    heights = [0, 0]
    for area, estates in report['按区域汇总'].items():
        col = 0 if heights[0] <= heights[1] else 1
        columns[col].append('<div style="margin-bottom:12px;">%s</div>'
                            % area_card(area, estates))
        heights[col] += card_weight(estates)

    parts = [
        '<div style="background:#f4f5f7;padding:16px;font-family:Arial,\'Microsoft YaHei\',sans-serif;color:#333;">',
        '<div style="font-size:18px;font-weight:bold;margin-bottom:16px;">浦东公租房 · 共%d套</div>'
        % report['房源总数'],
        '<table style="width:100%;border-collapse:collapse;"><tr>',
    ]
    for col, side_padding in ((0, 'padding:0 6px 0 0;'), (1, 'padding:0 0 0 6px;')):
        parts.append('<td style="width:50%;vertical-align:top;' + side_padding + '">'
                     + ''.join(columns[col]) + '</td>')
    parts.append('</tr></table></div>')
    return ''.join(parts)


def load_last_sent():
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data.get('last_sent') if isinstance(data, dict) else None


def save_last_sent(day):
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump({'last_sent': day}, f)
    os.replace(tmp, STATE_FILE)


def send_mail(report):
    mail_user = os.environ.get('MAIL_USER', '')
    mail_pass = os.environ.get('MAIL_PASS', '')
    receivers = [x.strip() for x in os.environ.get('MAIL_TO', '').split(',') if x.strip()]
    if not (mail_user and receivers):
        log('未配置 MAIL_USER/MAIL_TO，跳过发送')
        return False
    mail_host = os.environ.get('MAIL_HOST', 'smtp.163.com')
    mail_port = int(os.environ.get('MAIL_PORT', '465'))

    today = time.strftime('%Y-%m-%d', time.localtime())
    detail_time = time.strftime('%H:%M:%S', time.localtime())
    send_header = "[共{num}套]".format(num=report['房源总数']) \
        + "公租房信息汇总" + today + " " + detail_time
    msg = MIMEMultipart('alternative')
    msg['Subject'] = Header(send_header, 'utf-8')
    msg['From'] = mail_user
    msg['To'] = ",".join(receivers)
    msg.attach(MIMEText(report_to_html(report), "html", "utf-8"))

    try:
        if mail_port == 465:
            server = smtplib.SMTP_SSL(mail_host, mail_port, timeout=30)
        else:
            server = smtplib.SMTP(mail_host, mail_port, timeout=30)
        with server:
            if mail_pass:  # 本地调试 SMTP 无认证
                server.login(mail_user, mail_pass)
            server.sendmail(mail_user, receivers, msg.as_string())
        log('邮件发送成功：' + send_header)
        return True
    except (smtplib.SMTPException, OSError) as e:
        log('邮件发送失败：%s' % e)
        return False


def check_once():
    """每天发送一次符合条件的房源（面积过滤 + 黑名单小区排除）。"""
    today = time.strftime('%Y-%m-%d', time.localtime())
    if load_last_sent() == today:
        log('今天已发送过，跳过')
        return

    houses = [h for h in fetch_houses()
              if float(h['area'] or 0) >= min_area
              and h['project']['name'] not in estate_blacklist
              and not is_first_floor(h)
              and not is_old_rent(h)]
    report = build_report(houses)
    log('符合条件房源 %d 套' % len(houses))
    for attempt in range(3):
        if send_mail(report):
            save_last_sent(today)
            return
        if attempt < 2:
            time.sleep(180)
    log('本轮放弃发送，下轮重试')


if __name__ == '__main__':
    wait = 30 * 60
    while True:
        now = time.strftime("%H:%M:%S", time.localtime())
        # 每天9:30到10:00房源会被重置，10:23后再发当天列表；22:50后不打扰
        if "10:23:00" <= now <= "22:50:00":
            try:
                check_once()
            except Exception as e:
                log('本轮执行失败：%s' % e)
        else:
            log('非发送时段，休眠')
        time.sleep(wait)
