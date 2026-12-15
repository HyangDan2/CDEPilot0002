/**
 * UI language from the active Agent Profile (ui.locale, contract 1.1.0). Korean is the source text;
 * other locales map each Korean string to a translation. A missing entry falls back to Korean.
 * {name} placeholders are filled from the params object.
 */
export type Locale = "ko-KR" | "en-US";

const EN: Record<string, string> = {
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
