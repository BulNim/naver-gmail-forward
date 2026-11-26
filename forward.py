"""네이버 메일 받은메일함의 새 메일을 Gmail 로 전달한다.

- 받은메일함(INBOX)만 본다. 스팸메일함은 보지 않으므로 스팸은 전달되지 않는다.
- 메일을 읽음 처리하지 않는다(BODY.PEEK).
- 처리한 마지막 UID 를 state.json 에 남긴다. 처음 실행하면 기존 메일은 건너뛰고 기준점만 잡는다.
- 공개 저장소이므로 로그에는 개수만 찍는다. 제목·주소·본문은 절대 출력하지 않는다.

필요한 환경 변수(GitHub Secrets):
  NAVER_ID      네이버 아이디(@naver.com 앞부분)
  NAVER_APP_PW  네이버 애플리케이션 비밀번호
  GMAIL_TO      전달 받을 Gmail 주소
"""

import email
import email.policy
import imaplib
import json
import os
import smtplib
import sys
from email.header import decode_header, make_header
from email.utils import formataddr, make_msgid, parseaddr
from pathlib import Path

상태파일 = Path(__file__).with_name("state.json")
한번에_최대 = 30  # 한 번 실행에 전달할 최대 개수

# 원본에서 지우고 새로 쓸 헤더. 남겨 두면 Gmail 이 위조 메일로 의심하거나 반송한다.
지울_헤더 = [
    "From", "To", "Cc", "Bcc", "Sender", "Reply-To", "Return-Path",
    "Message-ID", "Delivered-To", "Received", "DKIM-Signature",
    "ARC-Seal", "ARC-Message-Signature", "ARC-Authentication-Results",
    "Authentication-Results", "Received-SPF", "X-Original-To",
]


def 상태_읽기():
    try:
        return json.loads(상태파일.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def 상태_저장(uidvalidity, last_uid):
    상태파일.write_text(
        json.dumps({"uidvalidity": uidvalidity, "last_uid": last_uid}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def 표시용_보낸사람(원래_From, 보내는주소):
    """주소는 네이버 계정 그대로 두고, 표시 이름에 원래 보낸 사람을 넣는다.
    예: "김갑열 <kimkap10@gmail.com> (네이버)" <kkl81@naver.com>"""
    이름, 주소 = parseaddr(str(make_header(decode_header(원래_From or ""))))
    if 이름 and 주소:
        표시 = f"{이름} <{주소}>"
    else:
        표시 = 이름 or 주소 or "알 수 없음"
    return formataddr((f"{표시} (네이버)", 보내는주소), charset="utf-8")


def 전달용_메일(원본_바이트, 보내는주소, 받는주소):
    msg = email.message_from_bytes(원본_바이트, policy=email.policy.compat32)
    원래_보낸사람 = msg.get("Reply-To") or msg.get("From") or ""
    원래_From = msg.get("From") or ""
    for h in 지울_헤더:
        while h in msg:
            del msg[h]
    msg["From"] = 표시용_보낸사람(원래_From, 보내는주소)
    msg["To"] = 받는주소
    if 원래_보낸사람:
        msg["Reply-To"] = 원래_보낸사람  # Gmail 에서 답장하면 원래 보낸 사람에게 간다
    if 원래_From:
        msg["X-Forwarded-From"] = 원래_From
    msg["Message-ID"] = make_msgid(domain="naver.com")
    return msg.as_bytes()


def main():
    아이디 = os.environ["NAVER_ID"].strip().removesuffix("@naver.com")
    비번 = os.environ["NAVER_APP_PW"].strip()
    받는주소 = os.environ["GMAIL_TO"].strip()
    보내는주소 = f"{아이디}@naver.com"

    imap = imaplib.IMAP4_SSL("imap.naver.com", 993)
    imap.login(아이디, 비번)
    typ, _ = imap.select("INBOX", readonly=True)
    if typ != "OK":
        print("실패: 받은메일함을 열 수 없음")
        return 1

    uidvalidity = imap.response("UIDVALIDITY")[1][0].decode()
    typ, data = imap.uid("SEARCH", None, "ALL")
    전체_uid = [int(x) for x in data[0].split()] if data and data[0] else []
    최대_uid = max(전체_uid, default=0)

    상태 = 상태_읽기()
    if 상태.get("uidvalidity") != uidvalidity:
        상태_저장(uidvalidity, 최대_uid)
        print(f"정보: 기준점 설정(기존 메일 {len(전체_uid)}통은 전달하지 않음)")
        imap.logout()
        return 0

    last = int(상태.get("last_uid", 0))
    새_uid = sorted(u for u in 전체_uid if u > last)[:한번에_최대]
    if not 새_uid:
        print("정보: 새 메일 없음")
        imap.logout()
        return 0

    smtp = smtplib.SMTP_SSL("smtp.naver.com", 465)
    smtp.login(아이디, 비번)
    보낸수 = 0
    try:
        for uid in 새_uid:
            typ, msgdata = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
            원본 = next((p[1] for p in msgdata if isinstance(p, tuple)), None)
            if typ == "OK" and 원본:
                smtp.sendmail(보내는주소, [받는주소], 전달용_메일(원본, 보내는주소, 받는주소))
                보낸수 += 1
            last = uid
            상태_저장(uidvalidity, last)  # 한 통마다 저장해서 중간 실패 시 중복 전달을 막는다
    except Exception as e:  # 공개 로그이므로 예외 내용(주소가 섞일 수 있음)은 출력하지 않는다
        print(f"실패: {type(e).__name__} - {보낸수}통 전달 후 중단, 다음 실행에서 이어서 처리")
        return 1
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
        imap.logout()

    print(f"성공: {보낸수}통 전달")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyError as e:
        print(f"실패: Secrets 누락 - {e.args[0]}")
        sys.exit(1)
    except imaplib.IMAP4.error:
        print("실패: 네이버 IMAP 로그인 거부 - IMAP 사용 설정, 애플리케이션 비밀번호, 해외 로그인 차단 여부 확인")
        sys.exit(1)
    except smtplib.SMTPAuthenticationError:
        print("실패: 네이버 SMTP 로그인 거부 - 애플리케이션 비밀번호 확인")
        sys.exit(1)
    except Exception as e:
        print(f"실패: {type(e).__name__}")
        sys.exit(1)
