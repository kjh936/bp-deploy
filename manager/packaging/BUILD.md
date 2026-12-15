# bp-deploy-manager.exe 빌드 메모

exe는 Windows에서 사람이 만듭니다(개발 환경에는 Windows 빌드 도구가 없습니다).

```
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r manager/requirements.txt pyinstaller
pyinstaller manager/packaging/manager.spec
```

결과: `dist\bp-deploy-manager.exe` (단일 파일). 저장소 루트에서 실행하세요.

묶이는 것: `manager/web`(정적 화면), `catalog/*.yaml`, `bpdeploy` 패키지, pyVmomi. `ovftool`은 묶지 않고 필요하지 않습니다.

확인 목록 (T-20, T-21, T-22는 랩에서):
1. 더블클릭하면 콘솔 창에 주소가 나오고 기본 브라우저에 화면이 열린다. `%LOCALAPPDATA%\bp-deploy-manager\logs\manager.log`가 생긴다.
2. 화면 1단계에서 새 프로젝트를 만들고 하이퍼바이저 추가·[연결 테스트]가 된다(KVM, ESXi, vCenter 각각).
3. 같은 PC의 다른 브라우저 탭에서 토큰 없이 `/api/app`을 열면 401이다. 다른 PC에서는 접속되지 않는다(T-22).
4. 빌드한 PC와 다른 Windows PC(Python 없음)에서도 1~3이 된다.
5. 코드 서명(권장): SmartScreen 경고를 줄이려면 사내 인증서로 서명한다 [추정: 인증서 유무].

문제 해결: `ModuleNotFoundError`가 나오면 `manager.spec`의 `hiddenimports`에 모듈 이름을 더하고 다시 빌드합니다. pyVmomi는 형식 모듈을 이름으로 불러오므로 `collect_all`로 통째로 묶습니다.

## 이미지 제작과 Packer 플러그인

이미지 제작 화면이 만드는 빌드 스크립트는 `packer init`(플러그인 내려받기)을 **저장소 모드가 online이고 설치된 플러그인이 하나도 없을 때만** 실행합니다(`packer plugins installed`로 확인). offline 모드에서는 내려받지 않으므로, 폐쇄망 빌드 서버에는 Packer 플러그인을 미리 설치해 두세요.

## GitHub Actions로 빌드 (Windows PC 없이)

`.github/workflows/build-manager-exe.yml`이 Windows 러너에서 같은 명령으로 exe를 만듭니다. main에 `manager/`, `bpdeploy/`, `catalog/`가 바뀌거나 PR이 올라오면 자동으로 돌고, Actions 탭의 [Run workflow]로 손으로도 돌릴 수 있습니다. 결과는 실행 화면 아래 Artifacts의 `bp-deploy-manager-exe`(zip 안에 exe와 SHA-256)에서 내려받습니다. 보관 기간은 30일입니다. 코드 서명은 하지 않으므로 처음 실행 때 SmartScreen 경고가 나올 수 있습니다.
