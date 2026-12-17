# NT548 nhóm 8: vận hành TripGuardian

Đồ án môn NT548 (DevOps). Sản phẩm là TripGuardian (lập lịch du lịch Đà Lạt, xem `README.md` ở gốc repo). Nhóm **không sửa chức năng sản phẩm**. Nhóm xây phần vận hành: CI/CD, load balancer, blue/green, canary, scale, AI ops, DataOps.

Thiết kế đã chốt: `docs/plans/2026-11-20-nt548-devops-design.md`. Đọc file đó trước nếu cần biết vì sao chọn cách này.

Đã làm gì, công nghệ nào, DataOps và AIOps đang chạy ra sao, còn lại gì: [PROJECT-STATUS.md](PROJECT-STATUS.md). Số đo và bằng chứng: [REPORT.md](REPORT.md). Sơ đồ kết nối (Mermaid, có màu): [DIAGRAMS.md](DIAGRAMS.md).

## Vấn đáp trong 6 phút

[Slide công khai](../reports/TripGuardian_NT548_Slides_Public.html) gồm 27 trang. Sau khi kéo nhánh `nt548/ops-dashboard-lab`, mở trực tiếp `docs/reports/TripGuardian_NT548_Slides_Public.html` bằng Chrome hoặc Edge. Có thể chép riêng tệp HTML sang máy khác. Ảnh, phông chữ, lời dẫn và bản phát lại DataOps, AIOps nằm trong tệp. Chỉ các liên kết ra ngoài như GitHub mới cần mạng.

- Dùng **← / →** để chuyển bước, **N** để xem lời dẫn và **F** để bật toàn màn hình. Bấm ảnh để phóng to, **Esc** để đóng.
- Nhấn **D** để mở trang 15. Chọn **Chạy đồng hồ 6 phút** cho năm kịch bản hoặc **Demo 01–05** để đến các kết quả CI, CD, canary, DataOps và AIOps ở trang 22–26.
- Bản lưu phát lại dữ liệu mẫu. AWS và PostgreSQL dùng ảnh chụp. Chỉ cần chạy dashboard bên dưới khi muốn diễn tập lại hoặc lấy số liệu mới.

### Dashboard chạy trên máy

Trên Windows, nhấp đúp [Start_Dashboard.cmd](../../ops/nt548/Start_Dashboard.cmd) để mở [PostgreSQL](http://127.0.0.1:8548/#database). Nếu dashboard đang chạy, tệp này mở lại trang và giữ nguyên chế độ hiện tại. Dùng Ctrl+C trong cửa sổ chạy dashboard để dừng. Có thể chạy từ gốc repo bằng lệnh sau.

```powershell
.\.venv\Scripts\python.exe ops/nt548/ops_live.py --aws --publish-db
```

Khi bật `--publish-db`, máy gửi hai chỉ số lên CloudWatch của lab (`NT548/DB`, `Stack=nt548-e2e`) mỗi giờ nếu có mẫu mới. `DbCheckFailures` đếm lỗi của lần kiểm tra, còn `DbBackupAgeHours` đo tuổi bản dump mới nhất trên S3. Thiếu dữ liệu thì bỏ qua chỉ số tương ứng. Máy lưu thời điểm gửi ở `state/e2e/dashboard-metric-times.json` để tránh gửi lặp khi khởi động lại. Việc gửi chỉ số không tạo bản sao lưu. Bỏ `--publish-db` để chỉ đọc AWS, bỏ cả hai cờ để dùng số liệu đã lưu và diễn tập cục bộ.

- **AIOps** → **Tạo lỗi 5xx và rollback**. Hai lô đầu đi qua Blue. Trong thử nghiệm canary, 10% yêu cầu vào Green và cứ năm yêu cầu Green có một lỗi. Sau khi đủ mẫu, `canary_watch.decide` quyết định với ngưỡng lấy từ `canary.yaml`. Bốn lô cuối kiểm tra phục hồi. Đây là HTTP mô phỏng trong bộ nhớ, hoàn toàn tách khỏi ALB. Các cột cập nhật theo từng lô.
- **AIOps** → chọn một trong bốn chuỗi mô phỏng → **Luna giải thích**. Tính lại bằng chứng với `incident.py`, gửi riêng bằng chứng của chuỗi đã chọn qua 9Router trên máy và kiểm tra mã bằng chứng trong câu trả lời. Nút này cần Node.js, 9Router có kết nối Codex Free và mạng. Mỗi lần gọi dùng khóa tạm và thu hồi sau khi gọi. Kết quả hợp lệ lưu trong `ops/nt548/state/e2e`. Các nhận xét này áp dụng cho dữ liệu mô phỏng của ca được chọn, độc lập với biểu đồ canary và AWS.
- **DataOps** → **Chạy 5 bước DataOps**. Xem tiến độ và số nơi còn phục vụ qua từng bước. Khi xong, biểu đồ đổi sang kết quả vừa đo. Dữ liệu thử nằm trong thư mục tạm.
- **PostgreSQL**. Mỗi phút, `ops_database.py` tìm lại EC2 Blue theo tên stack rồi dùng SSM chạy truy vấn chỉ đọc trong harness. Máy lưu tối đa 360 mẫu. Biểu đồ hiển thị tối đa 60 mẫu gần nhất. `db_check` kiểm tra bản ghi mồ côi, sức khỏe, migration và hành trình ghim release khi có dữ liệu. Chỉ kiểm tra B-tree nếu có sẵn `amcheck`. Số tệp dump và tuổi tệp dựa trên metadata S3. **Luna giải thích** gửi các chỉ số tổng hợp của mẫu gần nhất qua 9Router và lưu kết quả theo thời điểm mẫu. Không gửi nội dung hành trình hay thông tin đăng nhập.
- **AWS CloudWatch**. Với `--aws`, máy đọc dashboard `nt548-e2e` mỗi phút. Nếu cả hai nguồn AWS liên tục không phản hồi, sau ba lần thử máy chuyển sang kiểm tra ba phút một lần. Mỗi nguồn giữ kết quả thành công gần nhất. Để kết nối lại, cần có credential lab còn hiệu lực và hạ tầng [nt548-e2e](08-aws-infra.md) đang chạy ở `us-east-1`. Bấm **Đo ngay** trong PostgreSQL để thử sớm. Nếu credential thay đổi, tải lại trang sau khi dashboard nhận mẫu mới. Dashboard không tự tạo hạ tầng AWS.

### Mở lại sau khi tắt lab

Máy tự xuất `ops/nt548/state/e2e/NT548_Offline.html` sau mỗi đợt đo và sau lần diễn tập thành công. Có thể mở trực tiếp bằng trình duyệt mà không cần mạng, AWS hay 9Router. Tệp này chứa số liệu đã lưu và kết quả phân tích Luna thành công gần nhất cho từng ca, không chứa khóa phiên. Giữ thư mục `state/e2e` trên máy. Chỉ sao chép riêng tệp HTML nếu cần mang đi trình bày vì thư mục này còn chứa Terraform state. Các số liệu tổng hợp không dùng để khôi phục nội dung PostgreSQL.

### Báo cáo ngoại tuyến

Mở [dashboard ngoại tuyến](../reports/NT548_Dashboard.html) bằng trình duyệt để chọn một trong bốn ca AIOps, xem các bằng chứng E1…En và đối chiếu năm bước DataOps. Nút phát lại chỉ trình chiếu số liệu đã tính. Các ca dùng dữ liệu tổng hợp. Phần giải thích tiếng Việt được soạn theo từng ca, bên dưới là kết luận từ luật của `incident.py`. Các ca này không gọi LLM.

Chạy lại từ gốc repo rồi tải lại trang để xem kết quả mới.

```powershell
.\.venv\Scripts\python.exe ops/nt548/ops_dashboard.py
```

Lệnh trên chỉ tạo bản công khai từ dữ liệu tổng hợp. Khi lab `nt548-e2e` đang mở, có boto3 và AWS profile phù hợp, thêm `--aws` để đọc lại ba giờ metric và lịch sử cảnh báo Blue ở `us-east-1`. Bản có số liệu AWS được ghi riêng vào `ops/nt548/state/e2e/NT548_CloudWatch.html`, ngoài Git. Các khoảng trống biểu thị thiếu mẫu.

Mở PowerShell ở gốc repo, phóng to chữ và chạy lần lượt các lệnh bên dưới. Có thể diễn tập khi Learner Lab đã đóng. Máy cần môi trường Python của đồ án và scikit-learn. Lần đầu nên chạy trước để tạo bốn bộ dữ liệu mẫu trong `ops/nt548/state/e2e/defense-1214`. Chương trình dùng thư mục tạm riêng cho mỗi lần đổi phiên bản, không ghi vào dữ liệu web.

### 0:00–0:30 · Giới thiệu

Cho xem danh sách địa điểm trên web hoặc ảnh trong slide. Đặt hai câu hỏi. Nếu nguồn dữ liệu làm mất một phần địa điểm, hệ thống ngăn phát hành bằng cách nào? Nếu sau khi phát hành API trả lỗi, nhóm dựa vào đâu để chọn cách xử lý?

### 0:30–2:30 · DataOps

```powershell
.\.venv\Scripts\python.exe ops/nt548/defense_demo.py dataops
```

Chỉ vào `current` và số nơi được đọc lại sau từng lần chạy. Đây là các hàm kiểm tra và phát hành của dự án chạy trên dữ liệu tổng hợp.

| Thao tác | Dấu hiệu cần chỉ ra |
|---|---|
| Đặt A làm bản đang phục vụ | Ghi nhớ ID của A và 40 nơi |
| Đề xuất bản chỉ còn 32 nơi | Mất 20%, vượt ngưỡng 10% trong `data_check.yaml`. Bị chặn, ID vẫn là A |
| Đề xuất bản thiếu tọa độ | Lỗi trường `identity.lat` và `identity.lng`. ID vẫn là A |
| Phát hành B hợp lệ | ID đổi sang B, đọc lại 41 nơi |
| Chủ động rollback | Kiểm tra lại A, ID trở về đúng A, đọc lại 40 nơi |

Nếu thầy hỏi vì sao cần cả hai bước, giải thích rằng kiểm tra trước phát hành ngăn lỗi đã biết. Rollback dùng khi một bản qua kiểm tra nhưng có vấn đề phát hiện sau đó. Xem [DataOps](05-dataops.md) về hành trình ghim dữ liệu cũ.

### 2:30–5:00 · AIOps

```powershell
.\.venv\Scripts\python.exe ops/nt548/defense_demo.py aiops
.\.venv\Scripts\python.exe ops/nt548/defense_demo.py aiops --case llm_slow
```

Cả hai ca dùng chuỗi 240 mẫu giả lập, mỗi phút một mẫu. Mở mục **Evidence** trước khi đọc đề xuất.

- **Lỗi 5xx**. E2 cho thấy trung vị tăng từ 1 lên 32 lỗi/phút. E3 ghi thời điểm các bộ phát hiện báo động. E4 có mẫu log lỗi mới ở `POST /api/plan`. E6 ghi lần deploy trước đó 7 phút. Bản deploy là giả thuyết đáng kiểm tra. Có thể cân nhắc rollback sau khi đối chiếu hai màu.
- **Dịch vụ mô hình chậm**. E5 cho thấy trung vị thời gian gọi model tăng từ 0,8 lên 2,6 giây. E4 ghi nhận timeout. Kiểm tra gateway và dịch vụ phía sau trước. Trong lần diễn tập này EWMA phát hiện được, Isolation Forest không báo.

Nếu thầy hỏi AI nằm ở đâu, chỉ vào E3. Isolation Forest học từ các mẫu trước sự cố, EWMA theo dõi biến động bằng trung bình trượt có trọng số. Hệ thống kết hợp hai tín hiệu và yêu cầu hai điểm bất thường liên tiếp. Phần viết báo cáo dùng luật và mẫu cố định. Lệnh xử lý chỉ là gợi ý. Phần tự rollback canary có cơ chế riêng trong [tài liệu canary](03-canary-scale.md).

### 5:00–6:00 · Đối chiếu AWS

Trong CloudWatch ở `us-east-1`, mở **Alarms → All alarms → nt548-e2e-blue-unhealthy → History**. Nếu lab đã đóng, dùng phần `SEPARATE AWS RECORD` ở cuối lệnh AIOps trên máy đã lưu `blue-history.json`. Bản trích ngày 14/12/2026 cho thấy `UnHealthyHostCount` chuyển sang ALARM lúc 22:08:48 và về OK lúc 22:11:48 theo giờ Việt Nam. Đây là sự kiện AWS độc lập với hai ca giả lập. Lịch sử này chứng minh cảnh báo đổi trạng thái, chưa xác định nguyên nhân hay cơ chế phục hồi.

## Hệ thống đích

Triển khai thật lên **AWS Academy Learner Lab** (`us-east-1`, 50 USD mỗi người, không GPU), hạ tầng dựng và xóa bằng Terraform. Chi tiết và lý do: thiết kế bản 3 §5.

```mermaid
flowchart LR
  subgraph GH["GitHub"]
    PR[PR] --> CI["CI: test + nt548-ci<br/>+ diễn tập Compose/Nginx"]
    CI -->|merge main| IMG["image :sha → GHCR"]
  end
  IMG --> SR
  subgraph VPC["AWS VPC · 2 AZ · không NAT"]
    SR["EC2 ops: self-hosted runner<br/>+ Postgres"] -->|terraform apply| ALB
    ALB["ALB<br/>trọng số + sticky"] -->|w_blue| B["ASG blue ×1–3"]
    ALB -->|w_green| G["ASG green ×1–3"]
    B & G --> SR
  end
  CW["CloudWatch<br/>dashboard + alarm"] -.-> ALB
```

Mỗi máy app chạy một màu bằng Compose: web + harness + `model_gateway` + `llm-fake`, đọc dữ liệu mẫu `r-a` / `r-b`. GitHub không giữ key AWS: runner trong lab dùng `LabInstanceProfile`. Hết buổi chạy `nt548-aws-down` để giữ chi phí.

## Chia việc: khối × cặp

Hai cặp làm song song, chỉ gặp nhau ở **hợp đồng giữa khối** (thiết kế §7.1: tên image, `app.yml`, biến Terraform, thư mục dữ liệu mẫu, cổng LLM giả). Trong cặp, hai người tự chia issue con và review PR cho nhau.

| Cặp | Khối | Issue | Hướng dẫn |
|---|---|---|---|
| hohoangluan + `dinhlong06` | T8. Hạ tầng AWS: Terraform, ALB, ASG + scale, CloudWatch, giữ chi phí | #21 (con #22–#27) | `08-aws-infra.md` (cặp viết khi làm) |
| | T5. DataOps: dữ liệu mẫu, `data_check`, đổi / lùi release | #5 (con #8–#12) | [05-dataops.md](05-dataops.md) |
| LuanLuKim + `DontMadWhenBad` | T9. CI/CD và phát hành: CI, GHCR, diễn tập blue/green, deploy lên AWS, canary, k6 | #28 (con #1, #2, #3, #29) | [01-ci-cd.md](01-ci-cd.md), [02-bluegreen-lb.md](02-bluegreen-lb.md), [03-canary-scale.md](03-canary-scale.md) |
| | T4. AI ops (AIOps): phát hiện bất thường, mẫu log, tóm tắt sự cố, đo MTTD / MTTR; nền là LLM giả + `/metrics` gateway | #4 (con #13–#15, #18, #36–#39; #16, #17 không bắt buộc) | [04-aiops.md](04-aiops.md) |
| Cả bốn | T7. Báo cáo, slide (mỗi người viết phần của mình) | #7 | [07-sync-report.md](07-sync-report.md) |
| — | T6. Kubernetes `kind` (không bắt buộc) | #6 | [06-k8s-demo.md](06-k8s-demo.md) |

Mốc chung: chốt hợp đồng giữa khối trước 23/11, ghép trên lab demo (của LuanLuKim) ngày 28/11, chạy thử demo 02–03/12, nộp **thứ Sáu 11/12** (dời từ 04/12). Lịch từng cặp: thiết kế §7.

Mỗi việc một issue (nhãn `nt548` + `aws` / `cicd` / `aiops` / `dataops`). Ghi tiến độ vào issue, không ghi vào file này.

## Trạng thái (2026-11-20)

| Việc | Trạng thái |
|---|---|
| Fork sync với TripGuardian bản prod 2026-11-20 | xong (`a2f20126`) |
| GitHub Actions trên fork | bật; push **chưa** tự tạo run, phải bấm "Run workflow" (xem 01 §Bật Actions) |
| `test.yml` | web xanh; pytest đỏ khi nạp test vì `pyproject.toml` thiếu `trafilatura`, `cryptography`, `fastapi` (run `44743156261`) → việc đầu của T1 |
| `ops/nt548/`, workflow `nt548-*` | chưa có |

## Quy tắc của nhóm

1. **Chỉ thêm file có tiền tố `nt548`**: `ops/nt548/`, `docs/nt548/`, `tests/nt548/`, `.github/workflows/nt548-*.yml`. Nhờ vậy sync TripGuardian không bao giờ xung đột. Cần sửa file của TripGuardian (ví dụ `pyproject.toml`) thì mở PR lên TripGuardian, ghi số PR vào issue.
2. **Không đưa lên repo**: key model, token, `.env`, dữ liệu crawl (review, ảnh Maps, video TikTok). Repo này public.
3. Mỗi việc một nhánh `nt548/<mã>-<tên ngắn>` (ví dụ `nt548/t2-nginx`), mở PR vào `main`, một người khác review, CI xanh mới merge.
4. Tài liệu viết tiếng Việt; code, comment, tên file, commit message viết tiếng Anh (`RULE.md` §0).
5. Hướng dẫn trong `docs/nt548/` là kế hoạch: làm xong phần nào thì sửa file của mảng đó cho khớp với code thật (lệnh, cổng, tên file).

## Chạy thử sản phẩm trên máy mình

Cần Python 3.12, Node 24, Docker. Chưa có dữ liệu mẫu (T5) thì chỉ chạy được test và build web:

```sh
pip install -e ".[dev]" trafilatura cryptography fastapi   # ba gói cuối: tạm thời tới khi T1 sửa pyproject
python -m playwright install chromium
python -m pytest -q -x tests/planning                      # một nhóm test, nhanh
cd web && npm ci && npm run build
```

Lệnh trên chưa chạy thử trên máy sạch; ai chạy thì ghi kết quả vào issue T1.
