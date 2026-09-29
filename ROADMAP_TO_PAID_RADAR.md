> Execution index (2026-09-29): use [PLAN.md](PLAN.md),
> [CURRENT_STATE.md](CURRENT_STATE.md) and `tasks/phase-xx.md` for current work.
> This document preserves the detailed A–H requirements and the 2026-09-26 survey.
> Its implementation status and test counts are historical. Later code exists;
> implementation and live acceptance must be checked separately. Provider API
> details below must be reverified against official documentation when executing B.

# Kế hoạch hoàn thiện Paid Opportunity Radar

> Mốc khảo sát: 2026-09-26, `main` tại `31198b5`. Tài liệu này là kế hoạch triển khai từ mã hiện tại, không thay thế các nguyên tắc zero-trust của `MASTER_PLAN.txt` và `AGENTS.md`.

## 1. Đích sản phẩm và trạng thái hiện tại

**Đích:** mỗi lần quét trả về một danh sách nhỏ các công việc hoặc chương trình trả tiền **đang có hiệu lực**, **người ngoài có thể tham gia**, kèm URL chứng cứ, số tiền nếu xác định được, trạng thái nhận việc và hành động tiếp theo. `qualified` chỉ chứa cơ hội vượt cổng quyết định Python; mọi kết luận thiếu nguồn hoặc mâu thuẫn đi vào `review`.

Luồng hiện tại: `main.py` → `Scanner.run_scan()` → bốn kênh money (`paid_issue`, `paid_repo`, `security`, `grant`) → verifier từng track → `models.verify_money_track_outcome()` → `target_repo.json` và `handoff_manifest.json`. Có sharding, cursor, lịch sử quét, ghi file nguyên tử, GitHub token rotation, semantic JEV, LLM escalation tùy chọn và cache. `friendly_repo` có mã legacy nhưng không nằm trong registry chạy mặc định. Bộ test hiện tại: **456 passed**; chưa có benchmark live lặp lại và manual audit chứng minh precision/recall. `MASTER_PLAN.txt` ghi Phase 11 là *current*, nhưng mã đã có phần lớn Phase 11 và manifest Phase 15: coi đó là **implemented, chưa được nghiệm thu sản phẩm**.

Không dùng số phase đã viết để tuyên bố phần trăm hoàn thành. Cổng cuối là kết quả thực tế: phát hiện được nhiều cơ hội hiện hành từ nhiều repo, false positive thấp, resume ổn định và chi phí có giới hạn.

## 2. Quy tắc bắt buộc cho AI IDE trong mọi phase

1. Đọc `AGENTS.md`, `MASTER_PLAN.txt`, phase này và mã runtime liên quan. Liệt kê caller, dependency, test; báo cáo ngắn hiện trạng **trước khi sửa**.
2. Chỉ sửa phạm vi phase. Giữ nguyên chức năng đang chạy, đặc biệt GitHub token rotation, rate limit, state/cursor, sharder, daemon, CLI, provider fallback, atomic write và Pydantic validation.
3. Discovery ưu tiên recall; verification ưu tiên precision. JEV/LLM chỉ diễn giải nội dung nguồn, không tạo evidence, amount, actor, authority, timestamp, trạng thái issue hoặc quyết định `qualified`.
4. Trước mỗi thay đổi ngưỡng, query, TTL, score, output schema hoặc provider routing, ghi rõ hành vi trước/sau và test regression. Không mở rộng regex hoặc adapter vì giả định.
5. Mỗi phase có test mới hoặc test cập nhật dùng fixture phản ánh response thật; chạy test liên quan và toàn bộ regression khi chạm chính sách cuối. Lưu lệnh, exit code, số test, lỗi và dữ liệu benchmark. **Không có bằng chứng thì phase chưa hoàn thành.**
6. Một phase = một commit logic với message chi tiết. Không tự làm phase kế tiếp nếu cổng phase hiện tại chưa đạt. Báo cáo cuối theo đúng 8 mục của `AGENTS.md`, cộng câu trả lời ngắn: bottleneck nào được giải, độ phức tạp tăng/giảm, capability mới, thứ có thể bỏ sau này, và tác động đến cơ hội có tiền.
7. Live scan dùng output/state riêng cho từng lần thử; không trộn với production sink. Không đưa API key, raw auth header, hoặc dữ liệu nhạy cảm vào log, test artifact hay git.

## 3. Định nghĩa phép đo chung

Đơn vị là **canonical opportunity** (issue cụ thể hoặc chương trình cấp repo), không đếm nhiều query hit của cùng một đối tượng như nhiều cơ hội. Tập kiểm toán gồm toàn bộ `qualified` và mẫu phân tầng `review`/`reject` theo track và query family. Người kiểm toán mở URL nguồn, ghi `true_paid`, `applies_to_target`, `external_allowed`, `claimable_now`, `active_now`, `evidence_valid`, `reason`; trường hợp chưa chắc là `unknown`, không tính là đúng.

Mỗi phép so A/B phải giữ cùng số query/page, cửa sổ ngày, trạng thái ban đầu cô lập, tài khoản/token và quy tắc dừng. Nếu planned ≠ executed, kết quả **không hợp lệ**. Báo cáo ít nhất: unique candidates/query; payment verified/query; payment ∩ claimable/query; qualified/query; số repo khác nhau; precision trên mẫu audit; false negatives được phát hiện trong mẫu rejected; JEV/LLM calls, token, chi phí, cache hit và cost/qualified. Không đặt quota “phải tìm 10 kết quả” cho một lượt; số 0 hợp lệ nếu kiểm toán xác nhận không có cơ hội phù hợp.

## 4. Các phase theo thứ tự

### Phase A — Baseline tái lập và bộ dữ liệu kiểm toán

**Bottleneck:** 456 unit/integration test pass nhưng chưa biết radar tìm được gì trên GitHub thật.

**AI IDE làm:** kiểm tra config/credentials theo kiểu chỉ báo có/không, không in giá trị; đóng băng commit, query budget, date window và các trạng thái đầu; tạo runner hoặc hướng dẫn benchmark tối thiểu dùng output directory riêng; lưu manifest của từng run (commit, cấu hình không chứa bí mật, query planned/executed, pages, thời điểm, exit code). Chạy ít nhất 3 lượt có cùng ngân sách trên các cửa sổ đã định và lập bảng audit theo mục 3. Nếu không có credential, hoàn thiện harness/fixture và ghi `LIVE_VALIDATION_PENDING`; không tuyên bố phase đạt.

**Đạt khi:** có 3 lượt **hợp lệ** (lượt planned≠executed phải chạy bù), không phá production state; có danh sách URL và kết luận kiểm toán cho 100% qualified, tối đa 30 review và tối đa 30 reject mỗi lượt (lấy hết nếu ít hơn); có báo cáo yield, precision trên mẫu đã kiểm toán và chi phí. Nếu qualified bằng 0, báo cáo nguyên nhân theo phễu, không nới verifier.

**Phạm vi:** benchmark harness, tài liệu và test của harness; không sửa luật xác minh.

### Phase B — Command Code Provider API như một nguồn AI bổ sung

**Bottleneck:** JEV hiện gọi OpenRouter Decisions API bằng `OPENROUTER_API_KEY`; LLM escalation cũng phụ thuộc OpenRouter. Chưa có đường gọi Command Code.

**Thông tin đã xác minh từ tài liệu chính thức:** Command Code Provider API có `POST /provider/v1/systemone` cho `typesafe/jev`, `POST /provider/v1/chat/completions` cho các chat model phù hợp, `POST /provider/v1/messages` cho Claude và `GET /provider/v1/models` để kiểm tra `supported_endpoints`. Bearer key là API key Command Code. Người dùng xác nhận đang dùng gói **GOAT**, gói mà tài liệu công khai ghi có quyền Provider API. IDE vẫn phải kiểm tra key, quyền model và quota bằng một probe thật; quyền của gói không bảo đảm mọi model đều sẵn có. `/goal` là lệnh CLI, không phải tên gói hoặc endpoint API. Không dùng `/goal` hoặc headless CLI làm dịch vụ ngầm thay Provider API. Nguồn: <https://commandcode.ai/docs/provider>, <https://commandcode.ai/docs/reference/cli/models>.

**AI IDE làm:**

1. Lấy model catalog và `supported_endpoints` tại thời điểm tích hợp; test probe có kiểm soát để xác định key/plan, `typesafe/jev` và một chat model tùy chọn có quyền gọi. Phân biệt 401, 403, 429, 5xx và 400 model/endpoint; không tự đổi model khi 403 hoặc 400.
2. Thêm config tách **provider** khỏi **model**: ví dụ `JEV_PROVIDER=openrouter|commandcode`, `SEMANTIC_LLM_PROVIDER=openrouter|commandcode`, `COMMANDCODE_API_KEY`, `COMMANDCODE_JEV_MODEL=typesafe/jev`, `COMMANDCODE_CHAT_MODEL=<model-id>`. Giữ env cũ và mặc định cũ để backward compatibility. Ghi vào `.env.example`, không ghi key.
3. Tạo transport nhỏ cho Command Code dùng `httpx` sẵn có. Chuyển response `systemone` thành đúng shape mà `parse_jev_semantic_answers` nhận, giữ nguyên xác suất và usage. Chat response đi qua parser ngữ nghĩa hiện có. Chọn `/chat/completions` hoặc `/messages` theo model catalog, không đoán theo tên model. Không thêm SDK nếu `httpx` đủ dùng.
4. Nối vào `AIOrchestrator` và `SemanticReviewer` để JEV Command Code làm primary khi cấu hình, chat Command Code làm một escalation tùy chọn. Cache key phải chứa provider, model, schema và nội dung nguồn; đổi provider/model phải cache miss. Fallback OpenRouter/MiniMax hiện có vẫn dùng được theo cấu hình. Một semantic packet tối đa một JEV pass và một chat escalation; transport retry có giới hạn cho lỗi tạm thời, không “model shopping”.
5. Giữ nguyên final Python gate và quy tắc fail closed. Provider lỗi hoặc thiếu quota thì kết quả deterministic vẫn chạy, unresolved đi `review`; không nâng `SUSPECTED` thành `VERIFIED` bằng response model.

**Đạt khi:** contract test dùng response `systemone` và chat thực dạng; test 401/403/429/5xx, timeout, malformed, thiếu usage, cache invalidation, fallback và không lộ key đều pass; một smoke test có thật xác nhận JEV và model chat đã chọn hoạt động, ghi model ID, endpoint, token/cost và kết luận mà không lưu prompt chứa bí mật. Nếu key hoặc quyền model chưa cho phép probe, route Command Code được triển khai/test bằng mock nhưng phase ghi **integration pending**, không tuyên bố hoạt động live. So sánh cùng fixture OpenRouter vs Command Code; bất kỳ khác biệt qualified nào phải có audit nguồn.

**Phạm vi:** config, provider transport, routing, semantic cache, tests và docs cấu hình; không sửa query hoặc payment policy.

### Phase C — Đánh giá semantic trước khi bỏ rule

**Bottleneck:** chưa chứng minh JEV giảm false negative mà vẫn giữ precision.

**AI IDE làm:** chạy trên cùng corpus và cùng live budget ba chế độ: deterministic only; deterministic + JEV; deterministic + JEV + một LLM escalation. Đối chiếu từng thay đổi trạng thái với source span; kiểm toán mọi promotion/suppression. Kiểm tra trường hợp quote, bounty của issue khác, bình luận không có authority, reward đã kết thúc, claim đã được nhận và issue cũ được maintainer khôi phục. Chỉ đề xuất bỏ một rule regex khi có ca thực tế và bảng before/after; không bỏ rule bảo vệ nguồn chỉ vì model tự tin.

**Đạt khi:** báo cáo số true/false promotion, suppression, unresolved, precision, recall mẫu, escalation rate và cost/qualified; kiểm toán 100% cơ hội được promotion/suppression và 100% qualified của corpus; **0** promotion thiếu evidence hoặc tạo qualified giả; mọi promotion có source ID/span hợp lệ và qua final gate. Chỉ bỏ rule khi tập đối chứng chứng minh rule dư thừa và regression vẫn pass. Nếu số liệu không đủ, kết luận `KEEP_RULES` và chuyển sang thu thập thêm dữ liệu, không tuyên bố Phase 12 hoàn tất.

### Phase D — Tăng discovery recall theo blind spot đo được

**Bottleneck:** query theo từ khóa, page budget và 10 bình luận đầu + 20 bình luận cuối có thể bỏ sót cơ hội.

**AI IDE làm:** phân loại false negatives từ Phase A/C theo nguồn: query không trả về, bị pagination/cursor, prefilter, mất bình luận giữa, hoặc verifier. Chỉ sửa nguyên nhân có số liệu. Với mỗi query family hoặc nguồn mới, ghi candidate độc nhất, payment verified, claimable, qualified và API cost/query. Cân nhắc bổ sung truy xuất bình luận theo nhu cầu chỉ cho issue có tín hiệu thanh toán và chuỗi bình luận dài; không tải toàn bộ comment cho mọi issue. Kiểm tra bộ lọc repo nhỏ/stars/PR count bằng ca trả thưởng thật; chuyển tiêu chí quá sớm sang ranking khi có bằng chứng bỏ sót.

**Đạt khi:** trên benchmark cùng ngân sách, tăng số **cơ hội qualified được audit là thật** hoặc khôi phục ít nhất một false negative đã chứng minh; kiểm toán 100% qualified mới và không có false positive mới trong nhóm đó; không trùng canonical ID, cursor vẫn resume đúng và chi phí/query được ghi. Nếu không cải thiện, revert thay đổi query.

### Phase E — Current-state cho mọi money track

**Bottleneck:** `paid_issue` có claimability/freshness sâu; `paid_repo`, `security`, `grant` chủ yếu xác minh chính sách, chưa chắc có task hiện tại cho người ngoài.

**AI IDE làm:** với từng track, định nghĩa bằng chứng tối thiểu cho `program_active`, `external_eligible`, `current_entry_point` và `task_specific` nếu có. Tách nhãn `confirmed program` khỏi `actionable task` trong output/handoff mà vẫn giữ schema tương thích hoặc version rõ ràng. URL chính sách tồn tại không tự chứng minh chương trình đang mở. Chỉ thêm dữ liệu GitHub/official page cần thiết, ghi timestamp và nguồn; không biến sponsorship của repo thành thưởng contributor.

**Đạt khi:** fixture và live audit phân biệt được chương trình đang mở, chương trình cũ, chính sách disclosure không trả tiền, grant đã cấp cho dự án và task hiện có; `qualified actionable` không chứa ca đã đóng/không cho người ngoài. Mọi thay đổi output có migration/version và test đọc file cũ.

### Phase F — Adapter nền tảng có điều kiện

**Chỉ mở nếu Phase D/E chỉ ra nền tảng cụ thể gây miss hoặc không thể xác minh trạng thái qua GitHub.**

**AI IDE làm:** chọn đúng **một** nền tảng theo yield thực tế (ví dụ Algora, Polar hoặc Opire). Đọc API/tài liệu chính thức và điều khoản truy cập tại thời điểm làm; lấy amount, status, claim/assignee và source URL có thể kiểm chứng. So khớp repository/issue bằng identity xác định, kiểm tra conflict giữa platform và GitHub; lỗi platform dẫn tới review, không đoán.

**Đạt khi:** adapter khôi phục được ca bỏ sót đã ghi trong baseline hoặc loại được ca stale đã ghi; không tăng false positive; response fixture và smoke test live pass; chi phí và rate limit rõ. Không đạt thì không tích hợp adapter tiếp theo.

### Phase G — Handoff và vận hành an toàn

**Bottleneck:** manifest đã có nhưng chưa chứng minh một consumer dùng ổn định qua nhiều lần quét và rescan.

**AI IDE làm:** kiểm tra manifest của từng track với consumer fixture: target ID, repo, issue URL (nếu có), amount, evidence URL/text, claimability, freshness, recommended next action. Kiểm tra duplicate, update khi issue đóng/claim thay đổi, restart giữa ghi file, daemon nhiều vòng, provider thất bại và lịch sử scan. Handoff chỉ chuyển mục actionable; chương trình cấp repo không được giả thành issue có thể code ngay. Cập nhật README theo hành vi thật.

**Đạt khi:** các vòng scan lặp lại và restart không tạo manifest sai/duplicate, không giữ opportunity đã mất điều kiện qualified, consumer đọc được schema, state và sink nhất quán, regression pass. Có hướng dẫn vận hành và phục hồi không chứa secret.

### Phase H — Nghiệm thu MVP, sau đó production

**MVP:** ít nhất ba benchmark live hợp lệ trên các ngày khác nhau; qualified từ **nhiều repo**; mọi qualified được audit thủ công; không có fake/quoted reward, task unavailable hoặc stale rõ ràng; restart và provider failure an toàn; token và cost/qualified đo được; handoff có thể tiêu thụ. Không gắn nhãn MVP nếu chỉ test fixture pass. Không ép quota 10 qualified/lượt.

**Production:** tiếp tục chạy nhiều chu kỳ thực tế, ghi precision theo track, false negatives trong mẫu kiểm toán, cost/qualified, cache hit, yield/query, tuổi cơ hội và tỷ lệ handoff dùng được. Chỉ nâng trạng thái khi các chỉ số ổn định và có bằng chứng qua nhiều repo/ngày. Nếu qualified thấp, sửa bottleneck đã đo; không hạ cổng chứng cứ để tăng số lượng.

**Economic ranking (Phase 16 cũ):** chỉ xét sau khi có đủ cơ hội qualified thật và nhu cầu chọn việc. Ranking không được đổi payment verification hay eligibility. Không phải điều kiện bắt buộc để gọi radar là MVP.

## 5. Thứ tự thực thi và cổng dừng

`A baseline → B Command Code provider → C semantic evaluation → D discovery → E current-state → [F adapter nếu số liệu đòi hỏi] → G handoff/ops → H nghiệm thu`.

Phase A và điều kiện quyền API của B phải được làm rõ trước các kết luận về hiệu quả model. Phase C không bắt đầu bỏ rule khi chưa có live data. Phase F và economic ranking không tự động xảy ra. Với mỗi phase: báo cáo bằng chứng → review diff → test → commit riêng → xác nhận trạng thái git; nếu một điều kiện nghiệm thu thất bại, giữ phase ở `INCOMPLETE` và xử lý nguyên nhân trước khi mở phase kế tiếp.

## 6. Lệnh mở đầu cho AI IDE

```text
Read AGENTS.md, MASTER_PLAN.txt, and ROADMAP_TO_PAID_RADAR.md. Treat runtime code as authority. Work on exactly one phase, beginning with Phase A unless its acceptance evidence already exists. Before editing, inspect the relevant code, callers, config, and tests; report the current flow and measured bottleneck. Do not weaken deterministic zero-trust qualification to increase output count. Add meaningful tests, run them, gather the phase's required live evidence when credentials are available, document before/after behavior, and make one detailed commit only after the phase meets all acceptance criteria. If a gate fails, report PHASE INCOMPLETE and do not start the next phase.
```
