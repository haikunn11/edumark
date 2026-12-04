import type {
  ExtractedQuestion,
  QuestionGradingResult,
  SubmissionRecord,
} from '../core/types';
import { fitResultToMax, verifyQuestionsMathAggregate } from './mathVerifier';

export type GuideTargetTab = 'capture' | 'review' | 'crud' | 'admin' | 'share';
export type GuideFaqCategory = 'start' | 'capture' | 'review' | 'crud_excel' | 'security_share';

export interface GuideTourStep {
  stepNumber: number;
  id: string;
  badge: string;
  icon: string;
  title: string;
  subtitle: string;
  highlights: string[];
  proTip: string;
  targetTab: GuideTargetTab;
  ctaLabel: string;
}

export interface GuideFaqItem {
  id: string;
  category: GuideFaqCategory;
  categoryLabel: string;
  icon: string;
  question: string;
  answer: string;
  steps?: string[];
  targetTab: GuideTargetTab;
  actionLabel: string;
}

export interface QuickStartProgressInput {
  connectionConfigured: boolean;
  totalExams: number;
  totalSubmissions: number;
  approvedSubmissions: number;
}

export interface QuickStartChecklistItem {
  id: string;
  title: string;
  description: string;
  done: boolean;
  targetTab: GuideTargetTab;
  actionLabel: string;
}

export const SAMPLE_GUIDE_SUBMISSION_ID = 'sub_sample_guide_toan9';

export const SAMPLE_WORKSHEET_DATA_URI =
  'data:image/png;base64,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';

export const GUIDE_FAQ_CATEGORIES: ReadonlyArray<{
  id: GuideFaqCategory | 'all';
  label: string;
  icon: string;
}> = [
  { id: 'all', label: 'Tất cả', icon: '✨' },
  { id: 'start', label: 'Bắt đầu', icon: '🚀' },
  { id: 'capture', label: 'Chụp & AI', icon: '📸' },
  { id: 'review', label: 'Đối soát', icon: '📝' },
  { id: 'crud_excel', label: 'Kho & Excel', icon: '📚' },
  { id: 'security_share', label: 'Bảo mật & Cài App', icon: '🛡️' },
];

export const GUIDE_TOUR_STEPS: readonly GuideTourStep[] = [
  {
    stepNumber: 1,
    id: 'step_1_ai_modes',
    badge: 'Bước 1/5 • Khởi động 0đ',
    icon: '🚀',
    title: 'Chào mừng & 3 Chế độ Cổng AI 0đ',
    subtitle: 'Bắt đầu ngay trong 5 giây mà không cần thẻ tín dụng hay cấu hình máy chủ phức tạp.',
    highlights: [
      '🧪 Chấm thử Offline 1 chạm: Trải nghiệm trọn bộ luồng chấm & đối soát ngay trên máy mà không cần mạng hay API Key.',
      '🔑 Khóa Gemini cá nhân miễn phí: Dán mã AIza... từ Google AI Studio để chạy trực tiếp Swarm 2-Agent trên điện thoại.',
      '☁️ Cổng Edge Gateway của trường/nhóm: Nhập địa chỉ Gateway kèm mã Access Key do tổ chuyên môn cấp để dùng chung an toàn.',
      '⚡ Bấm "Thử Ngay Bài Mẫu" để mở sẵn 1 bài Toán lớp 9 đã chấm chi tiết từng bước biến đổi!',
    ],
    proTip:
      'Thầy cô mới mở App lần đầu nên bấm nạp Bài chấm mẫu ngay ở Bước 1 để làm quen màn hình Đối soát chỉ trong 30 giây.',
    targetTab: 'share',
    ctaLabel: 'Mở Cổng AI & Chia sẻ →',
  },
  {
    stepNumber: 2,
    id: 'step_2_capture_grade',
    badge: 'Bước 2/5 • Chụp & Chấm AI',
    icon: '📸',
    title: 'Chụp & Chấm nối tiếp 1–10 trang',
    subtitle: 'Đọc chữ viết tay Toán học tiếng Việt và chấm công bằng theo từng bước lập luận của học sinh.',
    highlights: [
      '🎯 Linh hoạt 2 chế độ: Chọn "AI Auto" tự chia điểm thông minh hoặc chọn "Đề chuẩn" có Barem cố định cho cả lớp.',
      '✍️ Tự lọc bỏ dòng gạch xóa: Nhận diện dòng học sinh gạch ngang làm nháp (is_strikethrough) để không trừ điểm oan.',
      '⚖️ Chấm Error Propagation: Nếu bước trên tính nhầm số nhưng bước dưới biến đổi đúng logic, AI vẫn bảo lưu điểm phương pháp.',
      '🛡️ Bền bỉ trên cả máy yếu: Tự khôi phục ảnh vừa chụp nếu tràn RAM hệ thống và có nút Hủy chấm chủ động bất cứ lúc nào.',
    ],
    proTip:
      'Đặt tờ bài làm phẳng dưới ánh sáng đều và nhắc học sinh ghi rõ Câu 1, Câu 2, Trang 1/2 để AI ghép nối mạch giải chính xác tuyệt đối.',
    targetTab: 'capture',
    ctaLabel: 'Mở màn hình Chụp & Chấm →',
  },
  {
    stepNumber: 3,
    id: 'step_3_review_approve',
    badge: 'Bước 3/5 • Đối soát 1-1',
    icon: '📝',
    title: 'Đối soát 1-1 & Chốt điểm chuẩn sư phạm',
    subtitle: 'AI kiểm chứng toán học từng dòng — quyền quyết định điểm số cuối cùng luôn thuộc về thầy cô.',
    highlights: [
      '🚦 Huy hiệu độ tự tin rõ ràng: 🟢 Xanh (khớp toán học), 🟡 Vàng (cần xem lướt), 🔴 Đỏ (chữ mờ hoặc sai lệch lớn).',
      '🔔 Thanh cảnh báo thông minh (computeAttention): Tự động đưa các câu lệch tiêu chí hoặc cần lưu ý lên đầu trang.',
      '🔄 Sửa OCR & Chấm lại 1 câu: Chạm sửa dòng chữ AI đọc nhầm rồi bấm "Chấm lại riêng 1 câu" cực nhanh mà không mất công chấm lại cả bài.',
      '✅ Ghi đè điểm & Duyệt bài: Chỉnh nhanh điểm từng câu, ghi lời phê động viên và bấm "Duyệt bài" để chốt điểm chính thức.',
    ],
    proTip:
      'Thầy cô chỉ cần tập trung kiểm tra các câu gắn nhãn 🟡 Vàng hoặc 🔴 Đỏ để tiết kiệm tới 80% thời gian chấm bài cả lớp.',
    targetTab: 'review',
    ctaLabel: 'Mở màn hình Đối soát →',
  },
  {
    stepNumber: 4,
    id: 'step_4_crud_excel',
    badge: 'Bước 4/5 • Kho bài & Excel',
    icon: '📚',
    title: 'Kho Đề thi, Bài chấm Offline & Xuất Excel Zalo',
    subtitle: 'Lưu trữ bền vững trong bộ nhớ máy và trích xuất bảng điểm chuẩn nhà trường chỉ với 1 chạm.',
    highlights: [
      '🪄 Tạo Barem mới bằng AI: Dán văn bản hoặc chụp tờ đề thi để AI tự bóc tách từng câu và gợi ý tiêu chí chấm điểm.',
      '💾 Lưu SQLite nội bộ điện thoại: Xem lại toàn bộ đề thi, bài chấm và ảnh chụp bài làm mượt mà ngay cả khi mất mạng.',
      '🔍 Tìm kiếm & Quản lý nhanh: Hỗ trợ tìm tên học sinh gõ không dấu, lọc bài cần kiểm tra, xóa lẻ hoặc xóa hàng loạt.',
      '📊 Xuất file Excel (.xlsx) 1 chạm: Tạo bảng điểm 2 sheet tiếng Việt gửi thẳng qua Zalo hoặc nhập vào VnEdu / SMAS.',
    ],
    proTip:
      'Trước khi chấm bài kiểm tra của cả lớp, hãy tạo sẵn 1 Đề chuẩn trong Kho bài để mọi học sinh được chấm trên cùng một thang điểm.',
    targetTab: 'crud',
    ctaLabel: 'Mở Kho bài & Xuất Excel →',
  },
  {
    stepNumber: 5,
    id: 'step_5_admin_share',
    badge: 'Bước 5/5 • Bảo mật & Chia sẻ',
    icon: '🛡️',
    title: 'Quản trị Check IP, Giới hạn Thiết bị & Chia sẻ App $0',
    subtitle: 'Kiểm soát an toàn hạn mức AI của tổ bộ môn và cài đặt miễn phí cho cả Samsung lẫn iPhone.',
    highlights: [
      '🔐 Mở khóa bằng Admin Token: Bật Check IP (Whitelist / Blacklist CIDR) để giới hạn truy cập trong mạng Wi-Fi nhà trường.',
      '📱 Giới hạn thiết bị chặt chẽ: Cài tổng số máy toàn hệ thống và cấp mã Access Key giới hạn số máy riêng cho từng giáo viên.',
      '📜 Nhật ký truy cập thời gian thực: Xem rõ IP, tên máy, trạng thái hoạt động và thu hồi thiết bị lạ ngay trên điện thoại.',
      '🎁 Chia sẻ App miễn phí $0: Gửi link tải file .apk cho máy Samsung/Android và mở qua Expo Go cho iPhone/iPad không tốn phí.',
    ],
    proTip:
      'Khi dùng chế độ Whitelist IP, hãy luôn bấm thêm địa chỉ IP hiện tại của máy quản trị vào danh sách Allow trước khi lưu.',
    targetTab: 'admin',
    ctaLabel: 'Mở Quản trị Bảo mật →',
  },
];

export const GUIDE_FAQ_ITEMS: readonly GuideFaqItem[] = [
  {
    id: 'faq_offline_demo',
    category: 'start',
    categoryLabel: 'Bắt đầu',
    icon: '🧪',
    question: 'Làm sao dùng thử ngay khi chưa có API Key hay mạng Internet?',
    answer:
      'EduMark AI tích hợp sẵn cả Bài chấm mẫu lẫn Chế độ Chấm thử Offline (mock_demo) hoạt động 100% nội bộ trên điện thoại mà không phát sinh bất kỳ cuộc gọi mạng nào.',
    steps: [
      'Cách nhanh nhất (1 chạm): Mở Cẩm nang hướng dẫn (nút ❓ trên thanh tiêu đề) và bấm "Thử Ngay Bài Mẫu" để xem ngay bài Toán lớp 9 đã chấm sẵn.',
      'Để thử tự chụp ảnh và bấm chấm Offline: Vào tab "Chia sẻ" -> Bật công tắc "Chế độ Chấm thử Offline" rồi sang tab "Chụp bài" trải nghiệm đầy đủ luồng chấm, chấm lại 1 câu và tạo Barem mẫu.',
    ],
    targetTab: 'share',
    actionLabel: 'Mở Cổng AI & Chấm thử →',
  },
  {
    id: 'faq_gemini_personal_key',
    category: 'start',
    categoryLabel: 'Bắt đầu',
    icon: '🔑',
    question: 'Cách lấy Gemini API Key miễn phí dán vào máy cá nhân?',
    answer:
      'Google cung cấp hạn mức Gemini Flash miễn phí rất rộng rãi cho giáo viên cá nhân. Mã khóa (bắt đầu bằng AIza...) được mã hóa an toàn trong SecureStore riêng trên máy của thầy cô.',
    steps: [
      'Mở trình duyệt vào trang Google AI Studio (aistudio.google.com/apikey) bằng tài khoản Gmail cá nhân.',
      'Bấm "Create API Key" và sao chép dãy mã key bắt đầu bằng "AIza...".',
      'Quay lại EduMark AI -> mở tab "Chia sẻ" -> dán vào ô "Khóa Gemini API cá nhân (Direct Key)" và bấm Lưu.',
    ],
    targetTab: 'share',
    actionLabel: 'Dán mã Gemini Key →',
  },
  {
    id: 'faq_auto_vs_rubric',
    category: 'capture',
    categoryLabel: 'Chụp & AI',
    icon: '⚖️',
    question: 'Nên chọn chế độ "AI Auto" hay tạo "Barem chuẩn" trước khi chấm cả lớp?',
    answer:
      'Tùy mục đích sử dụng: "AI Auto" cực tiện khi chấm nhanh bài lẻ hoặc bài tập tự luyện; còn "Barem chuẩn" đảm bảo tính đồng nhất tuyệt đối khi chấm bài kiểm tra định kỳ cả lớp.',
    steps: [
      'Dùng "AI Auto" khi: Chấm thử vài bài, bài tập về nhà hoặc đề có ghi sẵn điểm từng câu ngay trên giấy học sinh.',
      'Dùng "Barem chuẩn" khi: Chấm 30–45 bài kiểm tra 15 phút / giữa kỳ. Vào tab "Kho bài" -> Tạo đề mới bằng AI từ ảnh chụp tờ đề -> Chọn đề đó ở màn hình "Chụp bài" trước khi chụp.',
    ],
    targetTab: 'crud',
    actionLabel: 'Mở Kho Đề thi & Barem →',
  },
  {
    id: 'faq_strikethrough_error_propagation',
    category: 'capture',
    categoryLabel: 'Chụp & AI',
    icon: '✍️',
    question: 'Học sinh gạch xóa hoặc tính nhầm bước trên thì AI xử lý thế nào?',
    answer:
      'Hệ thống kết hợp nhận diện dòng gạch xóa (is_strikethrough) và bộ kiểm chứng đại số độc lập để chấm đúng tinh thần sư phạm, tránh trừ điểm kép của học sinh.',
    steps: [
      'Dòng gạch xóa / nháp: AI đánh dấu is_strikethrough = true và tự động loại khỏi bước kiểm tra nghiệm để học sinh không bị trừ điểm vì phần nháp đã bỏ.',
      'Tính nhầm bước trên (Error Propagation): Nếu học sinh nhân/cộng nhầm ở bước trung gian nhưng các bước biến đổi tiếp theo vẫn đúng logic phương pháp, AI chỉ trừ điểm bước tính sai, bảo lưu điểm phương pháp và gắn nhãn 🟡 Vàng để thầy cô xem lại.',
    ],
    targetTab: 'capture',
    actionLabel: 'Sang màn hình Chụp bài →',
  },
  {
    id: 'faq_multipage_ram_recovery',
    category: 'capture',
    categoryLabel: 'Chụp & AI',
    icon: '📸',
    question: 'Chụp bài nhiều tờ (1–10 trang) làm sao để chữ nét và không bị mất ảnh trên máy yếu?',
    answer:
      'App tự động thu gọn ảnh về kích thước chuẩn 1280px sắc nét và lưu thẳng xuống bộ nhớ bền vững ngay sau mỗi lần bấm máy, giúp máy Android/iPhone ít RAM vẫn chạy mượt.',
    steps: [
      'Đặt tờ giấy phẳng, đủ sáng, tránh bóng đổ che khuất dấu trừ (-) hoặc dấu phân thức.',
      'Nếu hệ điều hành tạm đóng App khi mở Camera trên máy yếu, EduMark AI sẽ tự động khôi phục trang ảnh vừa chụp ngay khi mở lại.',
      'Nếu lỡ bấm chấm nhầm đề, thầy cô có thể bấm nút "Hủy chấm" ngay lập tức để chỉnh lại.',
    ],
    targetTab: 'capture',
    actionLabel: 'Mở Camera Chụp bài →',
  },
  {
    id: 'faq_regrade_single_question',
    category: 'review',
    categoryLabel: 'Đối soát',
    icon: '🔄',
    question: 'Cách sửa chữ AI đọc nhầm và bấm "Chấm lại riêng 1 câu"?',
    answer:
      'Khi chữ viết tay quá mờ hoặc dính nét khiến OCR đọc nhầm một ký hiệu, thầy cô không cần chấm lại toàn bộ bài mà chỉ cần sửa đúng dòng đó và chấm lại riêng câu hỏi liên quan.',
    steps: [
      'Mở bài làm tại tab "Đối soát", đối chiếu ảnh gốc phía trên với các dòng chữ AI trích xuất bên dưới.',
      'Chạm vào dòng bị đọc nhầm để sửa lại biểu thức đúng theo bài viết thực tế của học sinh.',
      'Bấm nút "Chấm lại riêng 1 câu" ngay tại thẻ câu hỏi đó để AI và bộ giải Toán cập nhật lại điểm & nhận xét trong vài giây.',
      'Hoặc nhập thẳng điểm mong muốn vào ô điểm câu và bấm "Duyệt bài" để chốt điểm.',
    ],
    targetTab: 'review',
    actionLabel: 'Mở màn hình Đối soát →',
  },
  {
    id: 'faq_badges_attention_banner',
    category: 'review',
    categoryLabel: 'Đối soát',
    icon: '🚦',
    question: 'Ý nghĩa huy hiệu 🟢 Xanh / 🟡 Vàng / 🔴 Đỏ và thanh cảnh báo thông minh?',
    answer:
      'Bộ lọc ưu tiên computeAttention tự động rà soát toàn bài để thầy cô biết chính xác câu nào cần xem kỹ trước khi chốt điểm.',
    steps: [
      '🟢 Xanh: Chữ viết rõ, các bước biến đổi phương trình tương đương khớp 100% và đủ tiêu chí Barem.',
      '🟡 Vàng: Có bước làm tắt, thiếu điều kiện xác định nhẹ hoặc áp dụng Error Propagation cần thầy cô xác nhận.',
      '🔴 Đỏ / Cảnh báo lỗi: Chữ quá mờ, sai biến đổi toán học nghiêm trọng hoặc điểm thành phần đang lệch thang điểm.',
    ],
    targetTab: 'review',
    actionLabel: 'Xem Đối soát chi tiết →',
  },
  {
    id: 'faq_export_excel_zalo',
    category: 'crud_excel',
    categoryLabel: 'Kho & Excel',
    icon: '📊',
    question: 'Cách xuất bảng điểm Excel .xlsx gửi qua Zalo hoặc nhập VnEdu/SMAS?',
    answer:
      'Tính năng Xuất Excel đóng gói sẵn tệp .xlsx chuẩn tiếng Việt gồm 2 trang tính ("Bảng điểm" chi tiết từng câu và "Tổng hợp" thống kê lớp) mở tốt trên cả điện thoại lẫn máy tính.',
    steps: [
      'Vào tab "Kho bài", chọn mục Bài đã chấm và lọc theo mã đề hoặc tìm tên lớp cần xuất.',
      'Bấm nút "Xuất Excel (.xlsx)" để hệ thống sinh tệp bảng điểm ngay trên thiết bị (không cần mạng).',
      'Trong hộp thoại chia sẻ hiện ra, chọn gửi thẳng vào nhóm Zalo cá nhân/Cloud của tôi hoặc Lưu vào Tệp để đưa lên VnEdu / SMAS.',
    ],
    targetTab: 'crud',
    actionLabel: 'Mở Kho bài & Xuất Excel →',
  },
  {
    id: 'faq_storage_update_persistence',
    category: 'crud_excel',
    categoryLabel: 'Kho & Excel',
    icon: '💾',
    question: 'Ảnh bài làm lưu trên iPhone/Samsung có bị mất khi cập nhật App không?',
    answer:
      'Không bị mất! Toàn bộ dữ liệu đề thi và bài chấm được lưu trong cơ sở dữ liệu SQLite nội bộ, còn ảnh bài làm nằm trong thư mục tài liệu bền vững edumark_pages/ của ứng dụng.',
    steps: [
      'Trên iPhone (iOS): Khi cập nhật phiên bản mới khiến mã thư mục hệ thống (Container UUID) thay đổi, cơ chế resolvePageUri tự động ánh xạ lại đường dẫn ảnh mới.',
      'Trên Samsung / Android: Cài đè file .apk phiên bản mới giữ nguyên 100% Kho bài và khóa cài đặt cũ (lưu ý không gỡ cài đặt App cũ trước khi nâng cấp).',
      'Khi xóa bài chấm trong Kho bài, ứng dụng cũng tự động dọn sạch tệp ảnh tương ứng để tiết kiệm bộ nhớ điện thoại.',
    ],
    targetTab: 'crud',
    actionLabel: 'Kiểm tra Kho dữ liệu →',
  },
  {
    id: 'faq_error_codes_e007_e010',
    category: 'security_share',
    categoryLabel: 'Bảo mật & Cài App',
    icon: '🧭',
    question: 'Ý nghĩa các mã thông báo E007, E008, E009, E010 và cách xử lý nhanh?',
    answer:
      'Khi kết nối qua Cổng Edge Gateway của trường/nhóm, hệ thống bảo mật trả về mã rõ ràng để thầy cô và quản trị viên xử lý trong 10 giây:',
    steps: [
      'E007 (Thiếu hoặc sai Admin Token): Chỉ dành cho người quản trị cổng. Hãy kiểm tra lại mã Admin Token trong tab "Quản trị".',
      'E008 (Thiếu hoặc sai mã Access Key): Cổng đang bật yêu cầu mã truy cập. Hãy nhập đúng mã Access Key do tổ bộ môn cấp tại tab "Chia sẻ" rồi bấm Kích hoạt.',
      'E009 (Địa chỉ IP bị chặn bởi Check IP): Mạng Wi-Fi/4G hiện tại nằm trong Blacklist hoặc chưa có trong Whitelist của trường. Hãy chuyển sang Wi-Fi trường hoặc gửi IP hiện tại cho Admin mở khóa.',
      'E010 (Chạm trần Limit Device hoặc thiết bị bị khóa): Mã Access Key đã đủ số máy tối đa (ví dụ 2/2 máy). Nhờ Admin tăng hạn mức máy hoặc thu hồi thiết bị cũ không còn dùng.',
    ],
    targetTab: 'admin',
    actionLabel: 'Mở Kiểm tra Kết nối & Bảo mật →',
  },
  {
    id: 'faq_check_ip_limit_device',
    category: 'security_share',
    categoryLabel: 'Bảo mật & Cài App',
    icon: '🛡️',
    question: 'Cách cấu hình Check IP (Blacklist/Whitelist) và Limit Device (Access Key) mà không tự khóa mình?',
    answer:
      'Thực hiện đúng thứ tự an toàn dưới đây giúp tổ trưởng chuyên môn bảo vệ tuyệt đối tiền/hạn mức API mà không bao giờ vô tình chặn nhầm máy quản trị.',
    steps: [
      'Bước 1 (An toàn IP): Mở tab "Quản trị", nhập Admin Token. Xem dòng IP hiện tại của bạn (caller_ip) và bấm thêm quy tắc Allow cho IP/dải CIDR đó TRƯỚC khi chuyển chế độ Check IP sang "Whitelist".',
      'Bước 2 (Cấp mã Key theo giáo viên): Tạo mã Access Key riêng cho từng thầy cô (ví dụ GV-TOAN-01, tối đa 2 thiết bị) rồi gửi qua Zalo.',
      'Bước 3 (Bật giới hạn): Bật "Yêu cầu Access Key" và "Giới hạn số lượng thiết bị" để người lạ dù biết link Gateway cũng không thể dùng chùa.',
    ],
    targetTab: 'admin',
    actionLabel: 'Mở bảng Quản trị IP & Thiết bị →',
  },
  {
    id: 'faq_samsung_autoblocker_iphone_expogo',
    category: 'security_share',
    categoryLabel: 'Bảo mật & Cài App',
    icon: '📲',
    question: 'Cách cài đặt trên Samsung khi gặp cảnh báo Tự động chặn (Auto Blocker) & cách mở trên iPhone qua Expo Go?',
    answer:
      'Thầy cô có thể chia sẻ ứng dụng hoàn toàn miễn phí ($0) cho đồng nghiệp dùng cả điện thoại Samsung/Android lẫn iPhone/iPad.',
    steps: [
      'Trên Samsung (One UI 6 trở lên): Nếu máy báo "Tự động chặn (Auto Blocker)" khi mở file .apk, hãy vào Cài đặt máy -> Bảo mật và riêng tư -> Tự động chặn (Auto Blocker) -> Tạm tắt công tắc -> Cài xong EduMark AI rồi bật lại Auto Blocker như cũ.',
      'Trên các máy Android khác (Xiaomi, OPPO, Vivo...): Cho phép "Cài đặt ứng dụng không rõ nguồn gốc" cho trình duyệt Chrome / Zalo 1 lần khi mở tệp .apk.',
      'Trên iPhone / iPad ($0 không cần tài khoản Apple $99/năm): Cài ứng dụng "Expo Go" miễn phí từ App Store, sau đó quét mã QR hoặc bấm link dự án trong tab "Chia sẻ".',
    ],
    targetTab: 'share',
    actionLabel: 'Mở trang Tải & Chia sẻ App →',
  },
];

function normalizeVietnameseSearch(raw: string): string {
  return (raw ?? '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[đĐ]/g, 'd')
    .toLowerCase()
    .replace(/\s+/g, ' ')
    .trim();
}

export function filterGuideFaqItems(
  query: string,
  category: GuideFaqCategory | 'all' = 'all'
): GuideFaqItem[] {
  const byCategory =
    !category || category === 'all'
      ? [...GUIDE_FAQ_ITEMS]
      : GUIDE_FAQ_ITEMS.filter((item) => item.category === category);

  const normalizedQuery = normalizeVietnameseSearch(query);
  if (!normalizedQuery) {
    return byCategory;
  }

  const tokens = normalizedQuery.split(' ').filter(Boolean);
  if (tokens.length === 0) {
    return byCategory;
  }

  return byCategory.filter((item) => {
    const searchable = normalizeVietnameseSearch(
      [item.question, item.answer, item.categoryLabel, (item.steps ?? []).join(' ')].join(' ')
    );
    return tokens.every((tok) => searchable.includes(tok));
  });
}

export function buildQuickStartChecklist(input: QuickStartProgressInput): {
  items: QuickStartChecklistItem[];
  completedCount: number;
  totalCount: number;
  percent: number;
} {
  const items: QuickStartChecklistItem[] = [
    {
      id: 'setup_ai',
      title: 'Chọn Cổng AI hoặc bật Chấm thử Offline',
      description:
        'Bật Chấm thử Offline 1 chạm, dán Gemini API Key cá nhân miễn phí hoặc kết nối Edge Gateway của trường.',
      done: Boolean(input.connectionConfigured),
      targetTab: 'share',
      actionLabel: 'Cấu hình Cổng AI →',
    },
    {
      id: 'first_submission',
      title: 'Có bài chấm đầu tiên (chụp thật hoặc nạp bài mẫu)',
      description:
        'Chụp thử 1 trang bài làm học sinh hoặc bấm nạp Bài chấm mẫu hướng dẫn để xem chi tiết từng câu.',
      done: (input.totalSubmissions ?? 0) >= 1,
      targetTab: 'capture',
      actionLabel: 'Chụp hoặc thử mẫu →',
    },
    {
      id: 'custom_rubric',
      title: 'Tạo thêm 1 Đề thi / Barem riêng cho lớp của thầy/cô',
      description:
        'Vào Kho bài để tạo thêm ít nhất 1 Barem chấm chuẩn ngoài 2 đề mặc định (AI Auto & Toán 9 mẫu).',
      done: (input.totalExams ?? 0) > 2,
      targetTab: 'crud',
      actionLabel: 'Tạo Barem mới →',
    },
    {
      id: 'first_approval',
      title: 'Đối soát & bấm Duyệt chốt điểm bài đầu tiên',
      description:
        'Kiểm tra huy hiệu độ tự tin, chỉnh điểm hoặc nhận xét nếu cần và bấm nút Duyệt bài để hoàn tất quy trình.',
      done: (input.approvedSubmissions ?? 0) >= 1,
      targetTab: 'review',
      actionLabel: 'Đối soát & Duyệt →',
    },
  ];

  const totalCount = 4;
  const completedCount = items.reduce((acc, item) => acc + (item.done ? 1 : 0), 0);
  const percent = Math.round((completedCount / totalCount) * 100);

  return {
    items,
    completedCount,
    totalCount,
    percent,
  };
}

export function buildSampleGuidedSubmission(nowIso?: string): SubmissionRecord {
  const timestamp = nowIso && nowIso.trim() ? nowIso.trim() : new Date().toISOString();

  const extractedQuestions: ExtractedQuestion[] = [
    {
      question_id: 'Câu 1',
      question_text: 'Giải phương trình: 2x + 4 = 10',
      confidence: 0.99,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: '2x + 4 = 10',
          latex: '2x + 4 = 10',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.99,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: '2x = 10 - 4',
          latex: '2x = 10 - 4',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.98,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: '2x = 6',
          latex: '2x = 6',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.99,
        },
        {
          line_no: 4,
          page_no: 1,
          raw_text: 'x = 3',
          latex: 'x = 3',
          line_type: 'conclusion',
          is_strikethrough: false,
          confidence: 0.99,
        },
      ],
    },
    {
      question_id: 'Câu 2',
      question_text: 'Giải phương trình chứa ẩn ở mẫu: x/(x - 2) + 1 = 4/(x - 2)',
      confidence: 0.97,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: 'ĐKXĐ: x != 2',
          latex: 'ĐKXĐ: x \\neq 2',
          line_type: 'condition',
          is_strikethrough: false,
          confidence: 0.98,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: 'x/(x - 2) + 1 = 4/(x - 2)',
          latex: '\\frac{x}{x - 2} + 1 = \\frac{4}{x - 2}',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.97,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: 'x + x + 2 = 4',
          latex: 'x + x + 2 = 4',
          line_type: 'scratch',
          is_strikethrough: true,
          confidence: 0.94,
        },
        {
          line_no: 4,
          page_no: 1,
          raw_text: 'x + (x - 2) = 4',
          latex: 'x + (x - 2) = 4',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.98,
        },
        {
          line_no: 5,
          page_no: 1,
          raw_text: '2x - 2 = 4',
          latex: '2x - 2 = 4',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.98,
        },
        {
          line_no: 6,
          page_no: 1,
          raw_text: '2x = 6',
          latex: '2x = 6',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.99,
        },
        {
          line_no: 7,
          page_no: 1,
          raw_text: 'x = 3 (thỏa mãn ĐKXĐ)',
          latex: 'x = 3 \\text{ (thỏa mãn ĐKXĐ)}',
          line_type: 'conclusion',
          is_strikethrough: false,
          confidence: 0.99,
        },
      ],
    },
    {
      question_id: 'Câu 3',
      question_text: 'Tính giá trị biểu thức A = 3x - 5 tại x = 4',
      confidence: 0.96,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: 'Thay x = 4 vào A = 3x - 5:',
          latex: 'A = 3x - 5',
          line_type: 'text',
          is_strikethrough: false,
          confidence: 0.98,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: 'A = 3 * 4 - 5 = 10 - 5',
          latex: 'A = 3 * 4 - 5 = 10 - 5',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.96,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: 'A = 5',
          latex: 'A = 5',
          line_type: 'conclusion',
          is_strikethrough: false,
          confidence: 0.98,
        },
      ],
    },
  ];

  const rawResults: Array<{ targetMax: number; result: QuestionGradingResult }> = [
    {
      targetMax: 4.0,
      result: {
        question_id: 'Câu 1',
        suggested_score: 4.0,
        max_score: 4.0,
        confidence_badge: 'green',
        needs_review: false,
        review_reasons: [],
        teacher_summary_comment:
          'Biến đổi chuyển vế và tìm nghiệm x = 3 chính xác tuyệt đối ở cả 4 dòng.',
        criteria_evaluations: [
          {
            criterion_id: 'C1_1',
            name: 'Chuyển vế & thu gọn phương trình bậc nhất',
            earned_points: 2.5,
            max_points: 2.5,
            status: 'passed',
            feedback: 'Biến đổi 2x + 4 = 10 -> 2x = 6 đúng quy tắc chuyển vế đổi dấu.',
          },
          {
            criterion_id: 'C1_2',
            name: 'Chia hệ số & kết luận nghiệm x = 3',
            earned_points: 1.5,
            max_points: 1.5,
            status: 'passed',
            feedback: 'Tìm đúng nghiệm duy nhất x = 3.',
          },
        ],
      },
    },
    {
      targetMax: 3.0,
      result: {
        question_id: 'Câu 2',
        suggested_score: 3.0,
        max_score: 3.0,
        confidence_badge: 'green',
        needs_review: false,
        review_reasons: [],
        teacher_summary_comment:
          'Đặt đúng ĐKXĐ x ≠ 2, tự phát hiện và gạch bỏ dòng quy đồng nhầm (dòng 3), sau đó giải đúng x = 3 thỏa mãn ĐKXĐ.',
        criteria_evaluations: [
          {
            criterion_id: 'C2_1',
            name: 'Đặt điều kiện xác định & quy đồng khử mẫu',
            earned_points: 1.5,
            max_points: 1.5,
            status: 'passed',
            feedback: 'Nêu rõ ĐKXĐ x ≠ 2, đã tự gạch xóa dòng nháp sai dấu và quy đồng đúng x + (x - 2) = 4.',
          },
          {
            criterion_id: 'C2_2',
            name: 'Giải phương trình & đối chiếu ĐKXĐ',
            earned_points: 1.5,
            max_points: 1.5,
            status: 'passed',
            feedback: 'Thu gọn 2x = 6 -> x = 3 và có bước đối chiếu thỏa mãn ĐKXĐ.',
          },
        ],
      },
    },
    {
      targetMax: 3.0,
      result: {
        question_id: 'Câu 3',
        suggested_score: 1.5,
        max_score: 3.0,
        confidence_badge: 'yellow',
        needs_review: true,
        review_reasons: [
          'Phát hiện tính nhầm 3 * 4 = 10 ở dòng 2 (đúng là 12); đã áp dụng Error Propagation bảo lưu 1.5/3.0đ phương pháp thay số và bước trừ tiếp nối.',
        ],
        teacher_summary_comment:
          'Học sinh thay đúng x = 4 vào biểu thức A = 3x - 5 và tính đúng bước kế tiếp (10 - 5 = 5), nhưng nhân nhầm 3 * 4 = 10. Đề xuất bảo lưu 1.5/3.0đ phương pháp theo Error Propagation — mời thầy cô xem lướt và chốt điểm.',
        criteria_evaluations: [
          {
            criterion_id: 'C3_1',
            name: 'Thay đúng giá trị x = 4 vào biểu thức A',
            earned_points: 1.0,
            max_points: 1.0,
            status: 'passed',
            feedback: 'Thiết lập đúng biểu thức số A = 3 * 4 - 5.',
          },
          {
            criterion_id: 'C3_2',
            name: 'Thực hiện phép nhân 3 * 4',
            earned_points: 0,
            max_points: 1.5,
            status: 'failed',
            feedback: 'Tính nhầm 3 * 4 = 10 (giá trị đúng là 12).',
          },
          {
            criterion_id: 'C3_3',
            name: 'Thu gọn bước cuối theo kết quả trung gian (Error Propagation)',
            earned_points: 0.5,
            max_points: 0.5,
            status: 'passed',
            feedback: 'Tính đúng 10 - 5 = 5 nhất quán với bước trên, bảo lưu điểm kỹ năng thu gọn.',
          },
        ],
      },
    },
  ];

  const questionResults = rawResults.map(({ result, targetMax }) =>
    fitResultToMax(result, targetMax)
  );
  const mathVerification = verifyQuestionsMathAggregate(extractedQuestions);

  const aiTotalScore =
    Math.round(
      questionResults.reduce((sum, item) => sum + item.suggested_score, 0) * 100
    ) / 100;
  const totalPoints =
    Math.round(questionResults.reduce((sum, item) => sum + item.max_score, 0) * 100) / 100;

  return {
    submission_id: SAMPLE_GUIDE_SUBMISSION_ID,
    exam_id: 'TOAN9_01',
    exam_title: 'Kiểm tra 15p: Đại số Lớp 9 (Bài mẫu hướng dẫn)',
    student_name: 'Nguyễn Minh Anh — Lớp 9A1 (Mẫu)',
    status: 'FLAGGED_REVIEW',
    ai_total_score: aiTotalScore,
    final_score: aiTotalScore,
    total_points: totalPoints,
    needs_teacher_review: questionResults.some((q) => q.needs_review),
    teacher_note:
      'Bài mẫu minh họa: Câu 2 tự bỏ qua dòng gạch xóa; Câu 3 phát hiện lỗi số học & tính điểm Error Propagation.',
    page_uris: [SAMPLE_WORKSHEET_DATA_URI],
    extracted_questions: extractedQuestions,
    math_verification: mathVerification,
    question_results: questionResults,
    telemetry: {
      ocr_ms: 420,
      grading_ms: 510,
      total_tokens: 0,
      model: 'sample-guided-v1.1',
    },
    created_at: timestamp,
    updated_at: timestamp,
  };
}
