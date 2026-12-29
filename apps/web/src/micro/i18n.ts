/**
 * UI language from the active Agent Profile (ui.locale, contract 1.1.0). Korean is the source text;
 * other locales map each Korean string to a translation. A missing entry falls back to Korean.
 * {name} placeholders are filled from the params object.
 */
export type Locale = "ko-KR" | "en-US";

const EN: Record<string, string> = {
  "연결됨": "Connected",
  "일부 연결 실패": "Some servers failed",
  "연결 실패": "Connection failed",
  "등록된 서버 없음": "No servers registered",
  "연결 확인 중…": "Checking connection…",
  "'{id}' 프로필은 MCP를 쓰지 않습니다 (꺼짐). 연결 실패가 아닙니다. 프로필 탭에서 MCP를 쓰는 프로필로 바꿀 수 있습니다.":
    "Profile '{id}' does not use MCP (off). This is not a connection failure. You can switch to an MCP profile on the Profile tab.",
  "마지막 확인 {at}": "Last checked {at}",
  "아직 확인 전": "Not checked yet",
  "설정이 바뀌어 다시 확인이 필요합니다": "settings changed, check again",
  "확인 중…": "Checking…",
  "다시 확인": "Check again",
  "이 프로필은 MCP 서버 설정을 잠가 두었습니다. 상태 확인만 할 수 있습니다.":
    "This profile locks its MCP servers. You can only check their status.",
  "꺼짐": "Off",
  "확인 전": "Not checked",
  "프로필에서 막힘": "Blocked by profile",
  "삭제": "Remove",
  "마지막 대화에서 에이전트에 연결된 MCP 도구: {n}개": "MCP tools bound to the agent in the last chat: {n}",
  "에이전트 연결은 대화를 시작할 때 이루어집니다. 위 목록은 대화 없이 확인한 결과입니다.":
    "The agent binds tools when a chat starts. The list above was checked without a chat.",
  "MCP 서버 추가": "Add MCP server",
  "이름": "Name",
  "방식": "Transport",
  "실행 명령": "Command",
  "인자 (한 줄에 하나)": "Arguments (one per line)",
  "저장하고 확인": "Save and check",
  "원인 정보 (단독 실행 결과)": "Cause (server started alone)",
  "서버 프로그램(Node)이 시작되지 못했습니다. 보안 프로그램이나 실행 정책이 막았는지 담당자에게 확인하세요.":
    "The server program (Node) could not start. Ask your administrator whether security software or an execution policy blocked it.",
  "MCPilot 모듈 파일이 없거나 바뀌었습니다. 압축을 C:\\MicroAgent 처럼 짧은 로컬 경로에 다시 풀고, 백신이 파일을 격리했는지 확인하세요.":
    "MCPilot module files are missing or changed. Extract the zip again to a short local path such as C:\\MicroAgent, and check whether antivirus quarantined files.",
  "모듈 경로가 링크, 가상 드라이브나 동기화 폴더를 거칩니다. 일반 로컬 폴더에 압축을 다시 풀어 보세요.":
    "The module path goes through a link, a virtual drive or a synced folder. Extract the zip again to a plain local folder.",
  "서버를 따로 실행하면 정상으로 떠 있습니다. 앱 연결 단계의 문제이니 이 화면을 캡처해 전달해 주세요.":
    "The server stays up when started alone, so the problem is in the app's connection step. Please send a screenshot of this screen.",
  "산출물": "Files",
  "첨부는 {n}개까지입니다": "Up to {n} attachments",
  "대화 기록": "History",
  "provider 상태 확인 불가": "Provider status unavailable",
  "오프라인": "Offline",
  "새 대화": "New chat",
  "설정": "Settings",
  "백엔드에 연결하지 못했습니다: {e}": "Could not reach the backend: {e}",
  "모델 연결이 아직 설정되지 않았습니다.": "The model connection is not set up yet.",
  "설정 열기": "Open settings",
  "이 대화는 {tool} 승인을 기다리고 있습니다.": "This chat is waiting for approval of {tool}.",
  "도구": "tool",
  "불러오는 중…": "Loading…",
  "데스크톱 기능 권한이 거부되었습니다 (ACL): {m}": "Desktop feature permission was denied (ACL): {m}",
  "이 화면은 이전 백엔드에 연결된 화면입니다. 앱을 다시 시작해 주세요: {m}": "This screen belongs to a previous backend. Please restart the app: {m}",
  "백엔드가 응답하지 않습니다: {m}": "The backend is not responding: {m}",
  "데스크톱 기능 호출에 실패했습니다: {m}": "A desktop feature call failed: {m}",
  "상태": "Status",
  "닫기": "Close",
  "제목 없음": "Untitled",
  "{n}턴": "{n} turns",
  "저장된 대화가 없습니다": "No saved chats",
  "승인 대기": "Waiting for approval",
  "거절됨": "Rejected",
  "실패": "Failed",
  "실행 중": "Running",
  "완료": "Done",
  "작업 계획": "Plan",
  "복사": "Copy",
  "{tool} 실행을 승인할까요?": "Run {tool}?",
  "빈 값이 포함되어 있습니다 ({n}건)": "Contains empty value(s) ({n})",
  " 외 {n}건": " +{n} more",
  "계속 승인하거나 거절할 수 있습니다.": "You can still approve or reject.",
  "승인": "Approve",
  "거절": "Reject",
  "수정 후 승인": "Edit and approve",
  "생각 중": "Thinking",
  "답변 중": "Answering",
  "도구 실행 중": "Running a tool",
  "하위 작업 중": "Delegating",
  "실행 오류": "Run error",
  "중단됨": "Stopped",
  "{name} 빼기": "Remove {name}",
  "파일 첨부": "Attach file",
  "메시지 입력 (Shift+Enter 줄바꿈)": "Message (Shift+Enter for a new line)",
  "메시지 입력 (↑ 버튼으로 전송)": "Message (tap ↑ to send)",
  "중단": "Stop",
  "전송": "Send",
  "모델": "Model",
  "프로필": "Profile",
  "정보": "About",
  "바뀐 값이 없습니다": "Nothing changed",
  "설정을 저장했습니다": "Settings saved",
  "이 프로필은 설정 변경을 막아 두었습니다. 값만 볼 수 있습니다.": "This profile locks settings. Values are read-only.",
  "연결 준비됨": "Ready",
  "API 키 또는 주소가 필요합니다": "An API key or address is needed",
  "키": "key",
  "저장됨": "saved",
  "없음": "none",
  "저장됨 (바꿀 때만 입력)": "Saved (type only to change)",
  "입력": "Enter",
  "저장 중…": "Saving…",
  "저장": "Save",
  "다음 시작부터 '{id}' 프로필을 씁니다. 서버를 다시 시작하면 적용됩니다.":
    "'{id}' is used from the next start. Restart the server to apply it.",
  "다음 시작부터 '{id}' 프로필을 씁니다. 앱을 종료했다가 다시 실행하면 적용됩니다.":
    "'{id}' is used from the next start. Quit and reopen the app to apply it.",
  "가져온 프로필": "imported",
  "기본 제공": "bundled",
  "오류": "error",
  "사용 중": "Active",
  "사용": "Use",
  "내보내기": "Export",
  "프로필 가져오기 (.zip)": "Import profile (.zip)",
  "'{id}' 프로필을 가져왔습니다": "Imported profile '{id}'",
  "테마": "Theme",
  "시스템": "System",
  "밝게": "Light",
  "어둡게": "Dark",
  "제품": "Product",
  "엔진": "Engine",
  "계약": "Contract",
  "켜진 모듈": "Modules on",
  "주소": "Address",
  "온도": "Temperature",
  "최대 토큰": "Max tokens",
  "프로바이더": "Provider",
  "API 키": "API key",
  "모델 이름": "Model name",
  "추론": "Reasoning",
  "기본": "Default",
  "끔": "Off",
  "낮음": "Low",
  "보통": "Medium",
  "높음": "High",
  "AI Gateway 연결 (서버 플로우 컨트롤)": "AI Gateway connection (server flow control)",
  "모델 라우팅, 추론(Thinking/Reasoning) 정책, Fallback 및 토큰 한도는 AI Gateway 서버에서 중앙 제어됩니다.":
    "Model routing, thinking/reasoning policy, fallback, and token budgets are centrally managed by the AI Gateway server.",
  "직접 엔드포인트 연결": "Direct endpoint connection",
  "지정된 Base URL·Model·API Key로 직접 호출하며, 생성·추론 파라미터를 이 에이전트에서 직접 제어합니다.":
    "Calls the configured Base URL, Model, and API Key directly; generation and reasoning parameters are controlled by this agent.",
  "프로필 전환": "Switch profile",
  "프로필 목록 새로고침": "Refresh profiles",
  "목록 새로고침": "Refresh list",
  "새로고침 중…": "Refreshing…",
  "{name} 프로필로 전환했습니다": "Switched to '{name}' profile",
  "프로필 목록을 새로고침했습니다": "Refreshed profile list",
  "MCP 게이트웨이": "MCP Gateway",
  "도구 {n}개": "{n} tools",
};

const TABLES: Record<Locale, Record<string, string> | null> = { "ko-KR": null, "en-US": EN };
let current: Locale = "ko-KR";

export function setLocale(locale: string | undefined | null): void {
  current = locale === "en-US" ? "en-US" : "ko-KR";
  if (typeof document !== "undefined") document.documentElement.lang = current.slice(0, 2);
}

export const getLocale = (): Locale => current;

export function t(ko: string, params?: Record<string, string | number>): string {
  const table = TABLES[current];
  let s = (table && table[ko]) || ko;
  if (params) for (const [k, v] of Object.entries(params)) s = s.split(`{${k}}`).join(String(v));
  return s;
}
