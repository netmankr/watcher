# Cloudflare Worker로 재고 감시 → 폰 푸시 (PC 없이, 폰 브라우저만)

소요 시간 약 10~15분. 비용 0원(무료 플랜).

## 0. 먼저 알아둘 것 (중요)
네이버는 클라우드/데이터센터 IP를 차단하는 경우가 많습니다. Cloudflare도 같은 부류라 **막힐 수 있고, 올려보기 전에는 모릅니다.**
그래서 3단계에서 먼저 확인하고, 막혀 있으면 알려주도록(8단계) 만들었습니다. 막히면 맨 아래 "예비 경로"로 가세요.

## 1. 폰에 ntfy 앱 설치 + 주제 구독
1. 앱스토어/플레이스토어에서 **ntfy** 설치
2. `+` → 주제 이름에 **아무도 추측 못 할 긴 이름** 입력. 예: `nongshim-x7k29qpl4m` (이 이름을 아는 사람은 누구나 알림을 볼 수 있으니 비밀로)
3. 알림 권한 허용. Android는 앱 설정에서 우선순위 5(긴급) 알림이 **방해금지 모드를 뚫도록** 허용하세요.

## 2. Cloudflare Worker 만들기
1. 폰 브라우저에서 dash.cloudflare.com 가입/로그인 (PC 버전 보기 권장)
2. **Workers & Pages → Create → Create Worker** → 이름 입력(예: `stock-watch`) → Deploy
3. **Edit code** → 기존 코드를 전부 지우고 `worker.js` 내용을 붙여넣기 → **Deploy**

## 3. 환경변수 (Settings → Variables and Secrets)
| 이름 | 값 | 종류 |
|---|---|---|
| `NTFY_TOPIC` | 1단계의 주제 이름 | Text |
| `ADMIN_KEY` | 아무 긴 문자열 | **Secret** |

저장 후 Deploy.

## 4. 동작 확인 (브라우저 주소창)
Worker 주소가 `https://stock-watch.내계정.workers.dev` 라면:

- 알림 테스트: `.../?key=ADMIN_KEY값&test=1` → 폰에 "알림 테스트"가 오면 푸시 성공
- 네이버 조회 테스트: `.../?key=ADMIN_KEY값&check=1`
  - `OUT` 이 나오면 **정상** (지금 품절이니까)
  - `BLOCKED (HTTP 429 …)` → 네이버가 막음 → 아래 예비 경로
  - `UNKNOWN` → 페이지 구조가 예상과 다름. `&debug=1` 을 붙여 나온 글을 저에게 보내주세요. 판정 로직을 맞춰 드립니다.

## 5. 1분마다 실행 (Cron)
**Settings → Triggers → Cron Triggers → Add** → `* * * * *`
한 번 실행에 20초 간격으로 3회 점검하므로 실질 주기는 약 20초입니다.

## 6. (권장) KV 추가 — 중복 알림 방지 + 차단 알림
1. **Storage & Databases → KV → Create** (이름 아무거나)
2. Worker → **Settings → Bindings → Add → KV namespace** → 변수명 **`STATE`** 로 연결 → Deploy

KV가 없으면: 재고가 있는 동안 매 분 알림이 반복되고, 네이버 차단 시 알려주지 못합니다.

## 7. 알림이 오면
알림을 탭하면 해당 상품 페이지가 열립니다. 결제 시간을 줄이려면 미리:
- 네이버 앱/브라우저 **로그인 유지**, **네이버페이 카드·배송지 등록**, 지문/얼굴 결제 켜기
- 상품을 **장바구니에 미리 담기** (옵션 선택 단계 생략)

## 8. 한계
- 무료 플랜은 실행당 CPU 10ms 제한이 있습니다. 로그에 `exceeded CPU` 가 반복되면 `ROUNDS` 를 `1` 로 줄이거나 Workers Paid($5/월)로 올리세요.
- 네이버가 나중에 차단하면 KV가 있을 때 "감시 중단됨" 푸시가 옵니다. 이 푸시가 없다고 해서 정상이라는 뜻은 아니니(KV 미설정 시), 처음 며칠은 `check=1` 로 가끔 확인하세요.
- 자동 구매는 약관 위반·계정 정지 위험이 있어 넣지 않았습니다.

## 예비 경로: 안드로이드 폰에서 직접 실행 (Termux)
폰 자체가 **가정/모바일 회선 IP**라서 네이버가 막지 않을 가능성이 훨씬 높습니다.
1. F-Droid에서 **Termux** 설치
2. `pkg install python` 후 `naver_stock_watch.py` 를 폰으로 옮김
3. ```
   export NTFY_TOPIC="내주제이름"
   termux-wake-lock
   python naver_stock_watch.py
   ```
폰이 켜져 있고 Termux가 배터리 최적화에서 제외되어 있어야 합니다. 아이폰은 이 방식이 안 됩니다.
