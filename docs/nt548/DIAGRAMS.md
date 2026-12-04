# Sơ đồ kết nối của hệ thống NT548

Sáu sơ đồ dưới đây vẽ những gì đang chạy, theo code ở `main` ngày 04/12/2026. GitHub tự hiện hình từ code Mermaid. Chi tiết và số đo nằm ở `REPORT.md` và tài liệu của từng khối.

Màu dùng chung cho cả sáu sơ đồ:

| Màu | Loại |
|---|---|
| tím | GitHub: repo, Actions, GHCR, issue |
| cam | hạ tầng AWS: ALB, ASG, máy EC2, S3, SSM |
| xanh dương | container của app |
| xanh lá | dữ liệu: release địa điểm, Postgres, bản sao lưu |
| đỏ | giám sát: metric, log, alarm, mail |
| vàng | AIOps, LLMOps: phát hiện, chẩn đoán, canary model |
| xám | người |

## 1. Toàn cảnh trên AWS

Một lab AWS Academy, vùng `us-east-1`. Hai tầng Terraform: `bootstrap` sống suốt lab (mạng, bucket, máy ops); `envs/demo` dựng lúc bắt đầu buổi và xóa lúc kết thúc (ALB, hai ASG, giám sát).

```mermaid
flowchart LR
    accTitle: Toàn cảnh hệ thống trên AWS
    accDescr: Người dùng vào ALB, ALB chia traffic cho hai ASG blue và green. Máy app đọc Postgres trên máy ops. Runner trên máy ops chạy các job deploy, incident và database. Metric và log về CloudWatch, alarm gửi mail và mở issue.

    user(["Người dùng"])
    member(["Thành viên nhóm"])

    subgraph github["GitHub"]
        repo["Repo<br/>LuanLuKim/tripguardian-nt548"]
        actions["GitHub Actions<br/>runner của GitHub"]
        ghcr["GHCR<br/>image harness, web, llm-fake :sha"]
        issue["Issue nhãn incident"]
    end

    subgraph aws["AWS lab, us-east-1"]
        subgraph vpc["VPC 2 AZ, chỉ subnet public, không NAT"]
            alb["ALB :80<br/>2 target group, chia theo trọng số"]
            subgraph asg_b["ASG blue"]
                app_b["Máy app blue<br/>t3.small, Docker Compose"]
            end
            subgraph asg_g["ASG green"]
                app_g["Máy app green<br/>t3.small, Docker Compose"]
            end
            ops["Máy ops t3.small<br/>runner nt548-aws<br/>LabInstanceProfile"]
            pg[("Postgres 16<br/>container trên máy ops")]
        end
        s3[("S3 bucket<br/>tfstate + db-backup/")]
        ssm["SSM Parameter Store<br/>/nt548/database-url"]
        cw["CloudWatch<br/>metric, log, dashboard, alarm"]
        sns["SNS nt548-alarms"]
    end

    mail(["Mail của nhóm"])

    member -->|"push, PR, merge"| repo
    repo --> actions
    actions -->|"build, push"| ghcr
    repo -->|"job deploy, incident, db"| ops
    user -->|"HTTP"| alb
    alb -->|"w %"| app_b
    alb -->|"100 - w %"| app_g
    app_b & app_g -->|"pull image"| ghcr
    app_b & app_g -->|":5432"| pg
    ops --- pg
    ops -->|"terraform apply"| alb
    ops -->|"state, bản dump"| s3
    ssm -.->|"URL DB qua Terraform"| app_b & app_g
    app_b & app_g -->|"log container"| cw
    alb -->|"metric"| cw
    cw -->|"alarm"| sns --> mail
    ops -->|"incident.py đọc alarm"| cw
    ops -->|"mở issue"| issue

    classDef gh fill:#ede9fe,stroke:#7c3aed,stroke-width:2px,color:#3b0764
    classDef infra fill:#ffedd5,stroke:#ea580c,stroke-width:2px,color:#7c2d12
    classDef app fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#1e3a5f
    classDef data fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef mon fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef people fill:#f3f4f6,stroke:#6b7280,stroke-width:2px,color:#111827

    class repo,actions,ghcr,issue gh
    class alb,ops,ssm infra
    class app_b,app_g app
    class pg,s3 data
    class cw,sns,mail mon
    class user,member people
```

## 2. Bên trong một máy app

Mỗi màu chạy cùng bộ container. `edge`, `web` và `harness` chung một network namespace. Khi máy khởi động, user-data chạy `data_check` trên release của màu trước: release bị chặn thì app không bật, máy không bao giờ healthy, nên ALB không gửi traffic tới.

```mermaid
flowchart LR
    accTitle: Container trong một máy app
    accDescr: ALB gọi edge cổng 8080, edge chuyển cho web, web gọi harness. Harness đọc release dữ liệu và Postgres, gọi model gateway. Gateway chia traffic cho hai LLM giả theo trọng số. Log mọi container về CloudWatch.

    alb["ALB"]

    subgraph boot["User-data lúc khởi động"]
        gate{"data_check<br/>release của màu"}
        migrate["python -m db migrate"]
        up["docker compose up"]
    end

    subgraph host["Máy app, một màu"]
        edge["edge :8080<br/>edge.mjs"]
        web["web :28899<br/>server.mjs"]
        harness["harness :8769<br/>API + agent"]
        gw["model-gateway :30000<br/>/metrics"]
        v1["llm-fake-v1"]
        v2["llm-fake-v2"]
        release[("Release dữ liệu<br/>/data, chỉ đọc<br/>r-a hoặc r-b")]
    end

    pg[("Postgres trên máy ops")]
    logs["CloudWatch Logs<br/>/nt548/app-màu"]
    stop["Không bật app<br/>máy không healthy"]

    gate -->|"qua"| migrate --> up
    gate -->|"chặn"| stop
    alb -->|"HTTP"| edge --> web --> harness
    harness -->|"đọc"| release
    harness -->|"journey, người dùng"| pg
    harness -->|"mọi vai trò model"| gw
    gw -->|"LLM_WEIGHT_V1"| v1
    gw -->|"LLM_WEIGHT_V2"| v2
    edge & web & harness -.->|"awslogs"| logs

    classDef infra fill:#ffedd5,stroke:#ea580c,stroke-width:2px,color:#7c2d12
    classDef app fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#1e3a5f
    classDef data fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef mon fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef ai fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12

    class alb,migrate,up infra
    class edge,web,harness app
    class gw,v1,v2 ai
    class release,pg,gate data
    class logs,stop mon
```

## 3. CI/CD: từ PR tới traffic thật

Merge vào `main` là tự deploy, nhưng chỉ khi biến `NT548_DEPLOY_ENABLED` là `true` (lab đang bật). Bản mới luôn lên màu rảnh trước. Chỉ `canary_watch` được tự rollback.

```mermaid
flowchart TD
    accTitle: Luồng CI/CD từ PR tới promote
    accDescr: PR chạy test bắt buộc. Merge thì build image theo sha, deploy lên màu rảnh, cho 10 phần trăm traffic, canary_watch quyết promote hay rollback.

    pr["PR"]
    ci{"Check bắt buộc<br/>pytest, web, lint-test, app-smoke<br/>+ app-real, terraform test"}
    block["Không merge được"]
    merge["Merge vào main"]
    images["nt548-images<br/>build image :sha, push GHCR"]
    switch{"NT548_DEPLOY_ENABLED<br/>= true?"}
    idle["Thôi, không deploy"]
    deploy["nt548-deploy-aws trên runner máy ops<br/>terraform apply: màu rảnh nhận image mới"]
    canary["Canary: màu mới nhận 10 %"]
    watch{"canary_watch<br/>5xx, p95, đủ mẫu?"}
    promote["Promote: màu mới 100 %"]
    rollback["Rollback tự động<br/>màu cũ 100 %"]
    manual["Rollback tay<br/>action=rollback, 31 s"]

    pr --> ci
    ci -->|"đỏ"| block
    ci -->|"xanh"| merge --> images --> switch
    switch -->|"không"| idle
    switch -->|"có"| deploy --> canary --> watch
    watch -->|"ổn"| promote
    watch -->|"lỗi"| rollback
    promote -.->|"khi cần"| manual

    classDef gh fill:#ede9fe,stroke:#7c3aed,stroke-width:2px,color:#3b0764
    classDef infra fill:#ffedd5,stroke:#ea580c,stroke-width:2px,color:#7c2d12
    classDef good fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef bad fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef ai fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12

    class pr,ci,merge,images,switch gh
    class deploy,canary,manual infra
    class watch ai
    class promote good
    class block,rollback,idle bad
```

## 4. Giám sát và AIOps

Mọi alarm có tên bắt đầu bằng `nt548-`. Alarm vừa gửi mail qua SNS, vừa được `incident.py` gom bằng chứng rồi mở issue. Lệnh gợi ý trong issue không tự chạy; người quyết.

```mermaid
flowchart LR
    accTitle: Giám sát và AIOps
    accDescr: Metric của ALB, ASG, database và log container về CloudWatch. Alarm ngưỡng, alarm học được và alarm database gửi mail. Workflow incident mỗi mười phút gom bằng chứng, chạy detector và mẫu log, rồi mở issue.

    subgraph src["Nguồn"]
        m_alb["ALB: request, 5xx, p95,<br/>máy healthy theo màu"]
        m_asg["ASG, EC2: CPU, số máy"]
        m_db["NT548/DB: db_check,<br/>tuổi bản sao lưu"]
        m_log["Log container"]
        m_gw["Gateway /metrics<br/>theo upstream"]
    end

    subgraph cw["CloudWatch"]
        dash["Dashboard 8 ô"]
        a_fix["8 alarm theo màu<br/>+ 1 alarm ALB 5xx"]
        a_ad["6 alarm<br/>Anomaly Detection"]
        a_db["2 alarm database"]
    end

    sns["SNS → mail"]

    subgraph aiops["nt548-incident, 10 phút một lần"]
        inc["incident.py<br/>gom bằng chứng E1…En"]
        det["detect.py<br/>ngưỡng, EWMA, Isolation Forest"]
        pat["log_patterns.py<br/>Drain3"]
        dep["Deploy 30 phút trước alarm"]
        llm["LLM, tùy chọn<br/>chỉ được dẫn bằng chứng có thật"]
    end

    issue["Issue incident<br/>giả thuyết + lệnh gợi ý"]
    person(["Người trực"])

    m_alb & m_asg & m_db --> dash
    m_alb --> a_fix & a_ad
    m_db --> a_db
    m_log --> pat
    a_fix & a_ad & a_db --> sns
    a_fix & a_ad & a_db --> inc
    det & pat & dep --> inc
    m_gw -.-> inc
    inc -.-> llm -.-> inc
    inc --> issue --> person
    sns --> person

    classDef mon fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef ai fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef gh fill:#ede9fe,stroke:#7c3aed,stroke-width:2px,color:#3b0764
    classDef data fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef people fill:#f3f4f6,stroke:#6b7280,stroke-width:2px,color:#111827

    class m_alb,m_asg,m_log,m_gw,dash,a_fix,a_ad,a_db,sns mon
    class m_db data
    class inc,det,pat,llm ai
    class dep,issue gh
    class person people
```

## 5. DataOps: release dữ liệu và database

Hai việc riêng: release dữ liệu địa điểm (file, chỉ đọc) và Postgres của app (người dùng, journey, chuyến đi).

```mermaid
flowchart TD
    accTitle: DataOps cho release dữ liệu và database
    accDescr: Release dữ liệu qua data_check rồi lên màu rảnh, canary, promote hoặc lùi. Database được db_check kiểm mỗi giờ, sao lưu lên S3, diễn tập khôi phục; chỉ migration được tự sửa.

    subgraph rel["Release dữ liệu địa điểm"]
        make["sample-data/make.py<br/>r-a, r-b + bản hỏng cố ý"]
        dcheck{"data_check<br/>sha256, số nơi, tọa độ"}
        refuse["Chặn: màu đó không healthy<br/>traffic ở lại màu cũ"]
        idle["Màu rảnh phục vụ release mới"]
        rcan{"Canary"}
        rprom["Promote"]
        rback["Lùi release, 11 s<br/>màu cũ vẫn giữ release cũ"]
        pin["Journey ghim release lúc tạo<br/>release mất thì 409"]
    end

    subgraph db["Postgres của app, nt548-db mỗi giờ"]
        dbc{"db_check<br/>thiếu, hỏng, sức khỏe"}
        fix["--fix: chỉ chạy<br/>migration còn thiếu"]
        human(["Người quyết:<br/>khôi phục, REINDEX, ..."])
        metric["Metric NT548/DB<br/>alarm db-check"]
        dump["db_backup: pg_dump + sha256<br/>giữ 7 bản"]
        s3[("S3 db-backup/")]
        drill["Diễn tập: khôi phục vào DB tạm<br/>db_check + so số dòng"]
        age["Alarm db-backup-age<br/>bản mới nhất > 26 giờ"]
    end

    make --> dcheck
    dcheck -->|"đỏ"| refuse
    dcheck -->|"xanh"| idle --> rcan
    rcan -->|"ổn"| rprom
    rcan -->|"lỗi"| rback
    rprom -.-> pin

    dbc -->|"thiếu migration"| fix
    dbc -->|"hỏng"| human
    dbc --> metric
    dump --> s3 --> drill
    s3 --> age
    s3 -.->|"khôi phục thật,<br/>--confirm tên DB"| human

    classDef data fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef mon fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef infra fill:#ffedd5,stroke:#ea580c,stroke-width:2px,color:#7c2d12
    classDef people fill:#f3f4f6,stroke:#6b7280,stroke-width:2px,color:#111827

    class make,dcheck,idle,rprom,pin,dbc,fix,dump,s3,drill data
    class refuse,rback,metric,age mon
    class rcan infra
    class human people
```

## 6. Canary cho phiên bản model (LLMOps)

Bản model mới (v2) đứng sau `model-gateway` cùng bản cũ (v1). `model_canary.py` chỉ tăng trọng số cho bản đã qua eval gate.

```mermaid
flowchart LR
    accTitle: Canary cho phiên bản model
    accDescr: Bản v2 qua eval gate thì nhận lần lượt 10, 50, 100 phần trăm traffic của gateway. Bậc nào đỏ thì lùi về v1 và kiểm mọi câu về v1.

    v2["v2 mới"]
    gate{"Eval gate<br/>hợp lệ ≥ 95 %, lỗi ≤ 2 %, p95 ≤ 3 s"}
    blocked["Chặn: v2 giữ trọng số 0"]
    s10{"10 %"}
    s50{"50 %"}
    s100{"100 %"}
    promote["Promote: v2 100 %"]
    back["Lùi: v1 100 %, v2 0 %<br/>kiểm mọi câu về v1"]

    v2 --> gate
    gate -->|"đỏ"| blocked
    gate -->|"xanh"| s10
    s10 -->|"xanh"| s50
    s50 -->|"xanh"| s100
    s100 -->|"xanh"| promote
    s10 & s50 & s100 -->|"đỏ: v2 lỗi > 2 %,<br/>chậm, hay mất kết nối"| back

    classDef ai fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef good fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef bad fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d

    class v2,gate,s10,s50,s100 ai
    class promote good
    class blocked,back bad
```

Mỗi bậc gửi 200 câu qua gateway rồi đọc `/metrics` theo từng upstream. Workflow `nt548-model-canary` chạy bốn bài diễn tập (`REPORT.md` §6.5).
