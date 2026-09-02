# 개발자 / 빌드 안내

일반 사용법은 [README.md](README.md)를 참고하세요. 이 문서는 소스에서 직접 실행하거나,
exe를 새로 빌드하거나, 이 프로그램을 배포하려는 사람을 위한 내용입니다.

## 소스에서 직접 실행하기
```
pip install -r requirements.txt
python app.py
```
- 콘솔 창 없이 조용히 실행: `run_silent.vbs` 더블클릭
- 부팅 시 자동 실행: `run_silent.vbs` 바로가기를 `shell:startup` 폴더에 추가

## 파일 구성
- `app.py` — 메인 실행 (단일 인스턴스 뮤텍스 + 트레이 + 설정 창 루프 + 업데이트 확인)
- `engine.py` — 키보드/마우스 후크 + 대치 엔진 (클립보드 없이 SendInput으로 직접 입력)
- `gui.py` — 설정/편집 창 (Tkinter)
- `store.py` — 스니펫/설정 저장 (언어별 JSON, 스키마 검증). 데이터 위치는 항상
  `C:\Brevia`로 고정(그 폴더 자체를 못 쓰는 예외적인 경우에만 AppData로 폴백)
- `theme.py` — 색상/폰트 등 디자인 시스템 토큰. UI 색을 바꿀 땐 여기 한 곳만 고치면 됨
- `updater.py` — GitHub 릴리스 확인/다운로드/자기 교체 (아래 "릴리스 배포" 참고)
- `bump_version.py` — 빌드마다 버전 번호를 증가시키고 관련 파일을 생성 (build.bat이 호출)

## exe 빌드하기
`build.bat`을 실행하면 자동으로:
1. **버전 번호를 1 증가**시킵니다 (`VERSION` 파일, `MAJOR.MINOR.BUILD` 형식, 예: `1.0.5`).
   이 번호는 exe 파일 속성(우클릭 → 속성 → 자세히 → 파일 버전)과 프로그램 창 제목
   (`Brevia v1.0.5`)에 표시됩니다.
2. `dist\Brevia.exe`를 새로 빌드합니다(PyInstaller, 단일 파일).
3. exe + README.md를 묶어 `releases\Brevia-v<버전>.zip`으로 압축합니다.
4. 오래된 릴리스 zip은 최근 3개만 남기고 자동 정리합니다.

버전을 크게 올리고 싶으면(예: 1.0.x → 1.1.0) `VERSION` 파일을 원하는 값으로 직접 고쳐두고
다시 빌드하면, 그다음부터는 그 값을 기준으로 build 번호가 증가합니다.

빌드할 때마다 생성/갱신되는 파일(수동 편집 불필요, git에도 커밋하지 않음): `VERSION`,
`_version.py`, `version_info.txt`, `dist\`, `build\`, `releases\*.zip`.

exe가 실행 중이면 PyInstaller가 파일을 덮어쓸 수 없으므로, 빌드 전에 실행 중인
`Brevia.exe`를 먼저 종료해야 합니다.

## 릴리스 배포 (자동 업데이트가 실제로 동작하려면 필수)
`build.bat`으로 zip을 만드는 것만으로는 기존 사용자에게 업데이트 알림이 가지 않습니다.
`updater.py`는 **GitHub Releases**(태그 + 첨부 파일)를 확인하는데, 로컬 `releases\` 폴더의
zip은 여기 자동으로 올라가지 않기 때문입니다. 새 버전을 실제로 배포하려면 빌드 후 이
단계를 반드시 거쳐야 합니다:
```powershell
git tag vX.Y.Z          # VERSION 파일의 값과 정확히 일치시킬 것 (예: v1.0.20)
git push origin vX.Y.Z
gh release create vX.Y.Z "releases\Brevia-vX.Y.Z.zip" --title "vX.Y.Z" --notes "변경 내용"
```
`updater.py`는 최신 릴리스의 태그를 `_version.py`의 현재 버전과 비교해서, 더 새 태그가
있으면 사용자에게 물어본 뒤 그 릴리스에 첨부된 zip(안의 `Brevia.exe`)을 받아 실행 중인
exe를 교체+재시작한다(윈도우가 실행 중 파일을 잠그므로, 현재 프로세스가 완전히 끝날
때까지 기다리는 배치 스크립트를 통해 처리 — 자세한 동작은 `updater.py` 문서 주석 참고).
소스에서 `python app.py`로 실행 중일 때는(`sys.frozen`이 아님) 교체할 단일 exe가 없으므로
자동으로 건너뜁니다.

## 배포 시 고려사항 (서명 / SmartScreen)
exe는 기본적으로 **서명되지 않은 상태**로 빌드됩니다. 배포 대상과 채널에 따라 아래를
참고하세요 (최종 사용자가 경고를 만났을 때 할 일은 README.md에 이미 안내되어 있습니다).

**배포 채널에 따라 경고 발생 여부가 다릅니다**
Windows는 "인터넷/외부에서 받은 파일" 표시(Mark of the Web)가 붙은 파일에만 SmartScreen을
띄웁니다.
- 사내 공유 폴더·네트워크 드라이브로 전달 → 보통 이 표시가 안 붙어 경고가 뜨지 않습니다.
- 이메일 첨부, 웹 다운로드(GitHub 등) → 표시가 붙어 경고가 뜨는 게 일반적입니다.

**상용 Authenticode 인증서로 서명 (가장 확실, 유료)**
서명해두면 사내/외부 관계없이 모든 PC에서 경고 없이 실행됩니다. 인증서는 별도로
구매/발급받아야 하며, 이 저장소에서 자동으로 처리해줄 수 없는 부분입니다.

**자체 서명 인증서로 사내 배포 시 경고 없애기 (무료, 사내 전용)**
받는 PC가 그 인증서를 미리 신뢰하도록 설치해둔 경우에만 효과가 있으므로, IT가 관리하는
사내 PC 대상 배포에만 의미가 있고 불특정 외부 배포에는 도움이 되지 않습니다.
```powershell
# 1) 서명용 인증서 생성 (최초 1회)
$cert = New-SelfSignedCertificate -Type CodeSigningCert `
  -Subject "CN=Your Company" -CertStoreLocation "Cert:\CurrentUser\My"

# 2) exe에 서명 (signtool은 Windows SDK에 포함됨)
signtool sign /fd SHA256 /sha1 $cert.Thumbprint dist\Brevia.exe

# 3) 이 인증서를 배포 대상 PC들의 "신뢰할 수 있는 루트 인증 기관" 저장소에
#    미리 설치해둬야 경고가 사라집니다 (사내 GPO로 일괄 배포 권장).
```

**정리**
| 방법 | 비용 | 효과 범위 |
|------|------|-----------|
| 상용 Authenticode 인증서 서명 | 유료 | 모든 PC, 사내/외부 모두 경고 없음 |
| 자체 서명 인증서 | 무료 | 인증서를 미리 설치해둔 사내 PC만 경고 없음 |
| 무서명 배포 | 무료 | 받는 사람이 매번 직접 허용하거나, Mark of the Web이 안 붙는 채널을 골라야 함 |

## 기본 스니펫 커스터마이징
`store.py`의 `DEFAULT_SNIPPETS`는 최초 실행 시(언어별 스니펫 파일이 하나도 없을 때) 자동으로
생성되는 예시 데이터입니다. 지금은 `example@yourcompany.com`, `(회사명)` 같은 범용 placeholder로
채워져 있습니다. 특정 조직에 맞춰 배포하려면 이 값들을 실제 정보로 바꿔서 자체 빌드하면 됩니다
— 다만 그 결과물을 공개 저장소에 다시 올리거나 외부에 공유할 계획이 있다면 그 정보도 함께
공개된다는 점을 염두에 두세요.
