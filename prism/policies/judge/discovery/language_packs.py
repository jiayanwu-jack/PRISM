"""Multilingual vocabulary for finding and checking public roster pages.

The deterministic vocabulary is deliberately the first discovery layer: it is
fast, auditable and cannot invent links.  The source finder may ask an LLM to
choose from links already present on an official page only when these terms do
not identify a useful internal roster link.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path

from ..countries import canonical_country


LANGUAGE_PACKS = {
    "English": {
        "roster": [
            "team", "people", "leadership", "management", "staff",
            "directory", "officials", "members", "contacts", "our experts",
        ],
        "speakers": ["speakers", "agenda", "programme", "program", "panellists"],
        "tto": [
            "technology transfer", "knowledge transfer", "technology licensing",
            "commercialisation", "commercialization", "intellectual property",
            "ip & licensing", "spin-off licensing", "spin-out licensing",
            "research translation", "venture creation", "technology and licensing",
            "innovation office", "innovation services", "industrial relations", "technology advancement",
            "research commercialisation", "research commercialization",
        ],
        "senior": [
            "director", "head", "chief", "president", "chair", "manager",
            "vice president", "executive director",
        ],
    },
    "Chinese": {
        "roster": [
            "团队", "人员", "领导", "班子", "成员", "名录", "通讯录",
            "人员分工", "岗位职责", "工作人员", "联系我们",
        ],
        "speakers": ["演讲嘉宾", "讲者", "议程", "大会", "峰会", "论坛"],
        "tto": [
            "技术转移", "技术许可", "技术转让", "成果转化", "科技成果转化",
            "知识产权", "技术经理人", "商业化",
        ],
        "senior": ["主任", "副主任", "处长", "负责人", "经理", "院长", "董事"],
    },
    "Traditional Chinese": {
        "roster": [
            "人員職掌", "人員執掌", "人員", "職掌", "團隊", "成員", "主管",
            "組織", "通訊錄", "聯絡我們",
        ],
        "speakers": ["講者", "講師", "議程", "論壇", "研討會"],
        "tto": [
            "技術移轉", "技轉", "技術授權", "專利授權", "智慧財產", "智財",
            "研發成果", "產學合作",
        ],
        "senior": ["主任", "副主任", "執行長", "組長", "協理", "經理", "資深管理師"],
    },
    "Japanese": {
        "roster": [
            "メンバー紹介", "職員一覧", "組織・体制", "組織体制", "担当業務",
            "担当者一覧", "構成員", "チーム", "スタッフ", "メンバー", "役員",
            "職員", "担当者", "組織",
        ],
        "speakers": ["講演者", "登壇者", "プログラム", "議題"],
        "tto": [
            "技術移転", "産学連携", "産学官連携", "知的財産", "知財",
            "ライセンス", "事業化", "事業化推進", "研究推進",
        ],
        "senior": ["部長", "所長", "センター長", "室長", "課長", "理事", "代表取締役"],
    },
    "Korean": {
        # Korean institutional sites commonly concatenate navigation terms
        # (for example, 업무담당자 rather than 담당자).  Keep the compound
        # labels here because Unicode word-boundaries intentionally prevent a
        # short term from matching the middle of an unrelated word.
        "roster": [
            "업무담당자", "부서별 담당자", "담당자 안내", "담당자검색",
            "직원 찾기", "직원검색", "직원조회", "직원 안내", "업무분장",
            "담당업무", "조직 및 업무", "조직도", "직원", "담당자", "팀",
            "구성원", "임직원", "주요 인사",
        ],
        "speakers": ["연사", "발표자", "프로그램", "일정"],
        # Put dedicated TTO-unit labels before broad 산학협력, which alone is
        # normally a university-wide industry-academic collaboration office.
        "tto": [
            "기술이전센터", "기술사업화센터", "기술사업화실", "기술이전전담조직",
            "기술이전사업화", "기술이전·사업화", "기술사업화단", "지식재산관리팀",
            "지식재산팀", "기술이전", "기술사업화", "지식재산", "라이선싱",
            "기술지주회사", "특허기술사업화", "기술창업", "산학협력",
        ],
        "senior": [
            "센터장", "단장", "원장", "실장", "팀장", "부장", "본부장", "처장",
            "책임자", "수석", "이사", "대표",
        ],
    },
    "Thai": {
        "roster": ["ทีมงาน", "บุคลากร", "ผู้บริหาร", "เจ้าหน้าที่", "โครงสร้างองค์กร", "ติดต่อเรา"],
        "speakers": ["วิทยากร", "ผู้บรรยาย", "กำหนดการ", "การประชุม"],
        "tto": [
            "การถ่ายทอดเทคโนโลยี", "ทรัพย์สินทางปัญญา", "การอนุญาตใช้สิทธิ",
            "การใช้ประโยชน์เชิงพาณิชย์",
        ],
        "senior": ["ผู้อำนวยการ", "รองผู้อำนวยการ", "หัวหน้า", "ผู้จัดการ"],
    },
    "Vietnamese": {
        "roster": ["đội ngũ", "nhân sự", "ban lãnh đạo", "ban giám đốc", "hội đồng thành viên", "cán bộ", "danh bạ", "liên hệ", "giới thiệu"],
        "speakers": ["diễn giả", "chương trình", "lịch trình", "hội nghị"],
        "tto": [
            "chuyển giao công nghệ", "chuyển giao tri thức", "sở hữu trí tuệ", "thương mại hóa",
            "cấp phép công nghệ", "đầu tư công nghệ", "hợp tác doanh nghiệp", "doanh nghiệp khoa học công nghệ",
            "ươm tạo doanh nghiệp",
        ],
        "senior": ["tổng giám đốc", "giám đốc", "phó tổng giám đốc", "phó giám đốc", "chủ tịch", "trưởng phòng", "trưởng ban", "ủy viên"],
    },
    "Indonesian / Malay": {
        "roster": [
            "tim", "staf", "kakitangan", "pimpinan", "pengurusan", "pegawai",
            "direktori", "hubungi kami",
        ],
        "speakers": ["pembicara", "penceramah", "agenda", "program", "persidangan"],
        "tto": [
            "alih teknologi", "transfer teknologi", "pemindahan teknologi",
            "harta intelek", "kekayaan intelektual", "komersialisasi",
            "pelesenan", "lisensi",
        ],
        "senior": ["direktur", "pengarah", "ketua", "kepala", "manajer", "pengurus"],
    },
    "Filipino": {
        "roster": ["mga opisyal", "pamunuan", "kawani", "tauhan", "pangkat", "direktoryo"],
        "speakers": ["tagapagsalita", "programa", "kumperensya"],
        "tto": [
            "paglilipat ng teknolohiya", "intelektuwal na ari-arian",
            "komersyalisasyon", "paglilisensya",
        ],
        "senior": ["direktor", "pinuno", "tagapangulo", "tagapamahala"],
    },
    "Khmer": {
        "roster": ["ក្រុមការងារ", "បុគ្គលិក", "ថ្នាក់ដឹកនាំ", "អ្នកគ្រប់គ្រង", "រចនាសម្ព័ន្ធ", "ទំនាក់ទំនង"],
        "speakers": ["វាគ្មិន", "កម្មវិធី", "សន្និសីទ"],
        "tto": ["ផ្ទេរបច្ចេកវិទ្យា", "កម្មសិទ្ធិបញ្ញា", "ពាណិជ្ជកម្មភាវូបនីយកម្ម", "អាជ្ញាបណ្ណ"],
        "senior": ["នាយក", "ប្រធាន", "អ្នកគ្រប់គ្រង"],
    },
    "Lao": {
        "roster": ["ທີມງານ", "ພະນັກງານ", "ຜູ້ບໍລິຫານ", "ໂຄງສ້າງ", "ຕິດຕໍ່"],
        "speakers": ["ວິທະຍາກອນ", "ກຳນົດການ", "ກອງປະຊຸມ"],
        "tto": ["ການຖ່າຍທອດເຕັກໂນໂລຊີ", "ຊັບສິນທາງປັນຍາ", "ການຄ້າ"],
        "senior": ["ຜູ້ອຳນວຍການ", "ຮອງຜູ້ອຳນວຍການ", "ຫົວໜ້າ", "ຜູ້ຈັດການ"],
    },
    "Burmese": {
        "roster": ["အဖွဲ့", "ဝန်ထမ်း", "စီမံခန့်ခွဲမှု", "ခေါင်းဆောင်", "အဖွဲ့အစည်း", "ဆက်သွယ်ရန်"],
        "speakers": ["ဟောပြောသူ", "အစီအစဉ်", "ညီလာခံ"],
        "tto": ["နည်းပညာလွှဲပြောင်း", "ဉာဏပစ္စည်း", "စီးပွားဖြစ်", "လိုင်စင်"],
        "senior": ["ညွှန်ကြားရေးမှူး", "အကြီးအကဲ", "မန်နေဂျာ"],
    },
    "Tamil": {
        "roster": ["குழு", "பணியாளர்கள்", "நிர்வாகம்", "தலைமை", "அடைவு", "தொடர்பு"],
        "speakers": ["பேச்சாளர்கள்", "நிகழ்ச்சி நிரல்", "மாநாடு"],
        "tto": ["தொழில்நுட்ப பரிமாற்றம்", "அறிவுசார் சொத்து", "வணிகமயமாக்கல்", "உரிமம்"],
        "senior": ["இயக்குநர்", "தலைவர்", "மேலாளர்"],
    },
    "Tetum": {
        "roster": ["ekipa", "pesoál", "lideransa", "diresaun", "kontaktu", "membru"],
        "speakers": ["oradór", "programa", "konferénsia"],
        "tto": [
            "transferénsia teknologia", "propriedade intelektual",
            "komersializasaun", "lisensiamentu",
        ],
        "senior": ["diretór", "xefi", "jestor", "koordenadór", "reitór"],
    },
    "Portuguese": {
        "roster": ["equipe", "nossa equipe", "quem somos", "pessoal", "liderança", "direção", "diretoria", "contactos", "contato"],
        "speakers": ["orador", "programa", "conferência", "palestrantes", "programação"],
        "tto": [
            "transferência de tecnologia", "transferencia de tecnologia",
            "agência de inovação", "agencia de inovacao", "propriedade intelectual",
            "comercialização", "comercializacao", "licenciamento",
            "propriedade industrial", "inovação e transferência",
        ],
        "vc": ["capital de risco", "venture capital", "fundo de investimento", "investidores"],
        "senior": ["diretor", "diretora", "chefe", "gestor", "gestora", "gerente", "coordenador", "coordenadora", "reitor"],
    },
    "Spanish": {
        "roster": [
            "equipo", "nuestro equipo", "quienes somos", "quiénes somos",
            "directorio", "autoridades", "personal", "contacto", "organigrama",
        ],
        "speakers": ["expositores", "conferencistas", "ponentes", "agenda", "programa", "panelistas"],
        "tto": [
            "transferencia de tecnología", "transferencia tecnológica", "transferencia y desarrollo",
            "propiedad intelectual", "licenciamiento", "comercialización", "vinculación tecnológica",
            "oficina de transferencia", "innovación y transferencia", "gestión de la innovación",
            "desarrollo y transferencia",
        ],
        "vc": ["capital de riesgo", "venture capital", "fondo de inversión", "inversores"],
        "senior": [
            "director", "directora", "subdirector", "subdirectora", "gerente",
            "jefe", "jefa", "coordinador", "coordinadora", "presidente", "presidenta",
        ],
    },
    "German": {
        "roster": [
            "Team", "Mitarbeiter", "Ansprechpartner", "Leitung", "Organisation",
            "Kontakt", "Personen", "Geschäftsführung",
        ],
        "speakers": ["Referenten", "Sprecher", "Programm", "Konferenz", "Tagung"],
        "tto": [
            "Technologietransfer", "Patent- und Lizenzmanagement", "Lizenzierung",
            "Ausgründungen", "Ausgründung", "Patente und Lizenzen",
            "Wissens- und Technologietransfer", "Innovation und Transfer",
            "Verwertung", "Erfindung", "Forschungskooperation", "Industriekooperation",
            "Gründungsberatung", "Innovationsmanagement", "Transferstelle",
        ],
        "vc": ["Risikokapital", "Wagniskapital", "Beteiligungsgesellschaft", "Investmentteam"],
        "senior": [
            "Leiter", "Leitung", "Geschäftsführer", "Direktor", "Vorstand",
            "Abteilungsleiter", "Gruppenleiter", "Bereichsleiter",
        ],
    },
    "French": {
        "roster": [
            "équipe", "membres", "direction", "contact", "contacts", "personnel",
            "trombinoscope", "organigramme", "qui sommes-nous",
        ],
        "speakers": ["intervenants", "programme", "conférence", "colloque"],
        "tto": [
            "transfert de technologie", "valorisation", "propriété intellectuelle",
            "licences", "maturation", "innovation et valorisation",
            "commercialisation", "partenariats industriels", "relations entreprises",
            "SATT", "cellule de valorisation", "incubation",
        ],
        "vc": ["capital-risque", "fonds d'investissement", "équipe d'investissement", "investisseurs"],
        "senior": [
            "directeur", "directrice", "responsable", "chef de service",
            "président", "présidente", "délégué général",
        ],
    },
    "Swedish": {
        "roster": [
            "team", "kontakt", "medarbetare", "om oss", "personal",
            "organisation", "ledning",
        ],
        "speakers": ["talare", "program", "konferens"],
        "tto": [
            "tekniköverföring", "innovationsstöd", "kommersialisering",
            "nyttiggörande", "immateriella rättigheter", "licensiering",
        ],
        "vc": ["riskkapital", "investeringsfond", "investeringsteam", "investerare"],
        "senior": ["chef", "föreståndare", "direktör", "ansvarig", "ledare"],
    },
    "Italian": {
        "roster": [
            "team", "gruppo", "persone", "chi siamo", "contatti",
            "organizzazione", "direzione", "staff",
        ],
        "speakers": ["relatori", "programma", "conferenza", "panelisti"],
        "tto": [
            "trasferimento tecnologico", "ufficio di trasferimento tecnologico",
            "valorizzazione della ricerca", "terza missione", "proprietà intellettuale",
            "licensing", "brevetti", "commercializzazione",
        ],
        "vc": ["capitale di rischio", "venture capital", "fondo di investimento", "investitori"],
        "senior": ["direttore", "direttrice", "responsabile", "capo", "presidente", "amministratore delegato"],
    },
    "Finnish": {
        "roster": ["tiimi", "henkilöstö", "yhteystiedot", "johto", "ihmiset", "asiantuntijat"],
        "speakers": ["puhujat", "ohjelma", "konferenssi"],
        "tto": [
            "teknologiansiirto", "teknologian siirto", "innovaatio palvelut",
            "tutkimustulosten kaupallistaminen", "immateriaalioikeudet",
            "kaupallistaminen", "lisensointi",
        ],
        "vc": ["pääomasijoitus", "riskipääoma", "sijoitustiimi", "rahasto"],
        "senior": ["johtaja", "päällikkö", "toimitusjohtaja", "vastuuhenkilö", "partneri"],
    },
    "Norwegian": {
        "roster": ["team", "ansatte", "medarbeidere", "kontakt", "ledelse", "mennesker"],
        "speakers": ["foredragsholdere", "program", "konferanse"],
        "tto": [
            "teknologioverføring", "teknologioverforing", "kommersialisering",
            "forskningsinnovasjon", "immaterielle rettigheter", "lisensiering",
            "nyskaping",
        ],
        "vc": ["venturekapital", "risikokapital", "investeringsteam", "fond"],
        "senior": ["direktør", "leder", "daglig leder", "sjef", "partner"],
    },
    "Dutch": {
        "roster": ["team", "medewerkers", "mensen", "contact", "directie", "organisatie"],
        "speakers": ["sprekers", "programma", "conferentie"],
        "tto": [
            "kennisoverdracht", "technologieoverdracht", "technology transfer",
            "kennisvalorisatie", "valorisatie", "intellectueel eigendom",
            "commercialisering", "licenties",
        ],
        "vc": ["durfkapitaal", "investeringsfonds", "investeerders", "venture capital"],
        "senior": ["directeur", "hoofd", "bestuurder", "manager", "voorzitter", "partner"],
    },
    "Danish": {
        "roster": ["team", "medarbejdere", "kontakt", "ledelse", "organisation", "personer"],
        "speakers": ["talere", "program", "konference"],
        "tto": [
            "teknologioverførsel", "videnoverførsel", "kommercialisering",
            "innovation og erhvervssamarbejde", "immaterielle rettigheder", "licensering",
        ],
        "vc": ["venturekapital", "risikovillig kapital", "investeringsteam", "fond"],
        "senior": ["direktør", "leder", "chef", "administrerende direktør", "partner"],
    },
    "Greek": {
        "roster": [
            "ομάδα", "η ομάδα", "προσωπικό", "προσωπικό γραφείου",
            "άνθρωποι", "διοίκηση", "επικοινωνία", "στελέχη", "μέλη ομάδας",
        ],
        "speakers": ["ομιλητές", "πρόγραμμα", "συνέδριο"],
        "tto": [
            "μεταφορά τεχνολογίας", "γραφείο μεταφοράς τεχνολογίας",
            "μονάδα μεταφοράς τεχνολογίας",
            "μονάδα καινοτομίας και μεταφοράς τεχνολογίας",
            "γραφείο καινοτομίας", "αξιοποίηση έρευνας",
            "αξιοποίηση ερευνητικών αποτελεσμάτων", "πνευματική ιδιοκτησία",
            "εμπορική αξιοποίηση",
        ],
        "vc": ["επιχειρηματικά κεφάλαια", "επενδυτικό ταμείο", "επενδυτές"],
        "senior": [
            "διευθυντής", "διευθύντρια", "επικεφαλής", "πρόεδρος",
            "διαχειριστής", "προϊστάμενος", "προϊσταμένη",
            "επιστημονικός υπεύθυνος", "επιστημονική υπεύθυνη",
        ],
    },
    "Turkish": {
        "roster": [
            "ekip", "ekibimiz", "kadromuz", "personel", "çalışanlar",
            "yönetim", "iletişim", "uzmanlar", "organizasyon şeması",
        ],
        "speakers": ["konuşmacılar", "program", "konferans"],
        "tto": [
            "teknoloji transferi", "teknoloji transfer ofisi", "bilgi transferi",
            "teknoloji transfer merkezi", "fikri mülkiyet", "fikri sınai haklar",
            "ticarileştirme", "teknoloji ticarileştirme", "lisanslama",
            "üniversite sanayi işbirliği",
        ],
        "vc": ["girişim sermayesi", "risk sermayesi", "yatırım ekibi", "yatırım fonu"],
        "senior": [
            "direktör", "müdür", "müdür yardımcısı", "başkan", "genel müdür",
            "koordinatör", "koordinatör yardımcısı", "yönetici ortak",
        ],
    },
    "Hindi": {
        "roster": ["टीम", "कर्मचारी", "नेतृत्व", "प्रबंधन", "संपर्क", "विशेषज्ञ"],
        "speakers": ["वक्ता", "कार्यक्रम", "सम्मेलन"],
        "tto": [
            "प्रौद्योगिकी हस्तांतरण", "तकनीकी हस्तांतरण", "बौद्धिक संपदा",
            "व्यावसायीकरण", "लाइसेंसिंग", "उद्योग सहयोग",
        ],
        "vc": ["उद्यम पूंजी", "निवेश कोष", "निवेशक", "निवेश टीम"],
        "senior": ["निदेशक", "प्रमुख", "अध्यक्ष", "प्रबंधक", "मुख्य कार्यकारी अधिकारी"],
    },
    "Arabic": {
        "roster": [
            "فريق العمل", "فريقنا", "عن الفريق", "من نحن", "مجلس الإدارة", "الإدارة",
            "الهيكل التنظيمي", "اتصل بنا", "أعضاء", "القيادة",
        ],
        "speakers": ["المتحدثون", "المتحدثين", "جدول الأعمال", "برنامج", "مؤتمر"],
        "tto": [
            "نقل التكنولوجيا", "الملكية الفكرية", "تسويق التكنولوجيا",
            "الابتكار ونقل التقنية", "براءات الاختراع", "تراخيص", "حاضنة أعمال",
            "تسويق البحوث", "ريادة الأعمال", "مكتب الابتكار",
            "العلاقات الصناعية", "تطوير الابتكار", "تحويل البحوث",
            "الشراكات المعرفية",
        ],
        "senior": [
            "الرئيس التنفيذي", "مدير عام", "مدير", "رئيس", "نائب الرئيس",
            "رئيس مجلس الإدارة", "شريك إداري", "أمين عام",
        ],
    },
    "Hebrew": {
        "roster": ["צוות", "הנהלה", "מי אנחנו", "צור קשר", "חברי הנהלה", "אנשי קשר", "דירקטוריון"],
        "speakers": ["דוברים", "מרצים", "סדר יום", "תוכנית", "כנס"],
        "tto": [
            "מסחור טכנולוגיות", "העברת טכנולוגיה", "קניין רוחני", "רישוי",
            "פטנטים", "פיתוח עסקי", "יזמות וחדשנות", "חברות הזנק",
        ],
        "senior": ["מנכ\"ל", "מנהל", "סמנכ\"ל", "ראש", "יו\"ר", "שותף"],
    },
    "Russian": {
        "roster": [
            "команда", "сотрудники", "руководство", "контакты", "персонал",
            "специалисты", "структура", "состав центра",
        ],
        "speakers": ["спикеры", "докладчики", "программа", "конференция"],
        "tto": [
            "центр трансфера технологий", "трансфер технологий",
            "коммерциализация технологий", "коммерциализация разработок",
            "интеллектуальная собственность", "лицензирование технологий",
        ],
        "senior": ["директор", "руководитель", "начальник", "заместитель директора", "менеджер"],
    },
    "Polish": {
        "roster": ["zespół", "pracownicy", "kadra", "kontakt", "osoby", "struktura"],
        "speakers": ["prelegenci", "mówcy", "program", "konferencja"],
        "tto": [
            "centrum transferu technologii", "transfer wiedzy", "transfer technologii",
            "komercjalizacja", "własność intelektualna", "licencjonowanie",
        ],
        "senior": ["dyrektor", "kierownik", "koordynator", "menedżer", "zastępca dyrektora"],
    },
    "Czech": {
        "roster": ["tým", "zaměstnanci", "kontakty", "lidé", "pracovníci", "vedení"],
        "speakers": ["řečníci", "přednášející", "program", "konference"],
        "tto": [
            "centrum transferu technologií", "transfer znalostí", "transfer technologií",
            "komercializace", "duševní vlastnictví", "licencování",
        ],
        "senior": ["ředitel", "vedoucí", "manažer", "koordinátor", "zástupce ředitele"],
    },
    "Hungarian": {
        "roster": ["munkatársak", "csapat", "kapcsolat", "vezetőség", "személyzet", "szervezet"],
        "speakers": ["előadók", "program", "konferencia"],
        "tto": [
            "technológiatranszfer", "tudástranszfer", "kutatáshasznosítás",
            "szellemi tulajdon", "hasznosítás", "licencelés",
        ],
        "senior": ["igazgató", "vezető", "osztályvezető", "koordinátor", "menedzser"],
    },
    "Romanian": {
        "roster": ["echipa", "personal", "contact", "oameni", "conducere", "structură"],
        "speakers": ["vorbitori", "program", "conferință"],
        "tto": [
            "transfer tehnologic", "transfer de tehnologie", "valorificare",
            "proprietate intelectuală", "comercializare", "licențiere",
        ],
        "senior": ["director", "coordonator", "manager", "șef", "director adjunct"],
    },
    "Ukrainian": {
        "roster": ["команда", "працівники", "контакти", "персонал", "керівництво", "структура"],
        "speakers": ["спікери", "доповідачі", "програма", "конференція"],
        "tto": [
            "центр трансферу технологій", "трансфер технологій",
            "комерціалізація", "інтелектуальна власність", "ліцензування",
        ],
        "senior": ["директор", "керівник", "начальник", "заступник директора", "координатор"],
    },
    "Swahili": {
        "roster": [
            "timu", "uongozi", "watu wetu", "wafanyakazi", "wanachama",
            "uongozi wa juu", "mawasiliano", "muundo wa shirika", "wataalamu",
        ],
        "speakers": ["wasemaji", "wazungumzaji", "ratiba", "mkutano", "kongamano"],
        "tto": [
            "uhawilishaji teknolojia", "uhamishaji teknolojia", "ubunifu",
            "miliki bunifu", "biashara ya teknolojia", "uendelezaji teknolojia",
            "leseni za teknolojia", "kituo cha ubunifu", "haki miliki",
        ],
        "senior": [
            "mkurugenzi", "mkurugenzi mkuu", "mkuu wa kitengo", "meneja",
            "mwenyekiti", "makamu wa rais", "afisa mkuu mtendaji",
        ],
    },
    "Afrikaans": {
        "roster": [
            "span", "ons mense", "leierskap", "personeel", "kontakte",
            "bestuurspan", "struktuur",
        ],
        "speakers": ["sprekers", "program", "konferensie", "paneellede"],
        "tto": [
            "tegnologie-oordrag", "tegnologieoordrag", "kommersialisering",
            "intellektuele eiendom", "innovasie", "lisensiëring",
            "navorsingskommersialisering", "innovasiekantoor",
        ],
        "senior": [
            "direkteur", "besturende direkteur", "hoof", "bestuurder",
            "president", "voorsitter", "uitvoerende beampte",
        ],
    },
    "Amharic": {
        "roster": [
            "የቡድን አባላት", "አመራር", "ሰራተኞች", "ስራ አስኪያጆች", "አድራሻ", "አባላት",
        ],
        "speakers": ["ተናጋриዎች", "የውይይት አባላት", "መርሃግብር", "ጉባኤ"],
        "tto": [
            "የቴክኖሎጂ ሽግግር", "ፈጠራ", "የአእምሮአዊ ንብረት",
            "የንግድ ስራ ፈጠራ", "የቴክኖሎጂ ፈቃድ", "ኢኖቬሽን",
        ],
        "senior": [
            "ዳይሬክተር", "ዋና ዳይሬክተር", "ኃላፊ", "ስራ አስኪያጅ", "ፕሬዝዳንት", "ሊቀመንበር",
        ],
    },
    "Yoruba": {
        "roster": [
            "ẹgbẹ", "awọn olori", "awọn oṣiṣẹ", "itọsọna", "awọn ọmọ ẹgbẹ", "olubasọrọ",
        ],
        "speakers": ["awọn agbọrọsọ", "eto", "apejọ"],
        "tto": [
            "gbigbe imọ-ẹrọ", "isọdọtun", "idagbasoke imọ-ẹrọ", "ohun-ini ọgbọn",
            "iṣowo imọ-ẹrọ",
        ],
        "senior": ["oludari", "olori", "alaga", "oluṣakoso"],
    },
    "Hausa": {
        "roster": [
            "kungiya", "shugabanci", "ma'aikata", "jagoranci", "lambobin sadarwa",
        ],
        "speakers": ["masu magana", "tsari", "taro"],
        "tto": [
            "canja wurin fasaha", "kirkire-kirkire", "mallakar fasaha",
            "kasuwancin fasaha", "bunkasa fasaha",
        ],
        "senior": ["darakta", "shugaba", "manaja", "babban darakta"],
    },
    "Icelandic": {
        "roster": [
            "teymi", "starfsfólk", "stjórnendur", "starfsmenn",
            "stjórn", "tengiliðir", "hafa samband",
        ],
        "speakers": ["fyrirlesarar", "dagskrá", "ráðstefna", "málþing"],
        "tto": [
            "tækniflutningur", "þekkingarflutningur", "hugverkaréttindi",
            "markaðsvæðing", "leyfisveitingar", "nýsköpun",
        ],
        "senior": [
            "forstjóri", "framkvæmdastjóri", "deildarstjóri", "stjórnandi",
            "sviðsstjóri",
        ],
    },
    "Persian": {
        "roster": ["تیم", "کارکنان", "مدیریت", "رهبری", "اعضا", "تماس"],
        "speakers": ["سخنرانان", "برنامه", "کنفرانس", "نشست"],
        "tto": [
            "انتقال فناوری", "انتقال تکنولوژی", "مالکیت فکری",
            "تجاری‌سازی", "تجاری سازی", "صدور مجوز", "نوآوری",
        ],
        "senior": ["مدیر", "مدیرعامل", "رئیس", "سرپرست", "معاون"],
    },
}


COUNTRY_LANGUAGES = {
    "brunei": ["Indonesian / Malay"],
    "brunei darussalam": ["Indonesian / Malay"],
    "cambodia": ["Khmer"],
    "china": ["Chinese"],
    "mainland china": ["Chinese"],
    "indonesia": ["Indonesian / Malay"],
    "japan": ["Japanese"],
    "laos": ["Lao"],
    "lao pdr": ["Lao"],
    "malaysia": ["Indonesian / Malay"],
    "myanmar": ["Burmese"],
    "philippines": ["Filipino"],
    "the philippines": ["Filipino"],
    "singapore": ["Chinese", "Indonesian / Malay", "Tamil"],
    "south korea": ["Korean"],
    "korea, south": ["Korean"],
    "korea": ["Korean"],
    "republic of korea": ["Korean"],
    "thailand": ["Thai"],
    "timor-leste": ["Tetum", "Portuguese"],
    "east timor": ["Tetum", "Portuguese"],
    "vietnam": ["Vietnamese"],
    "viet nam": ["Vietnamese"],
    "germany": ["German"],
    "austria": ["German"],
    "switzerland": ["German", "French"],
    "france": ["French"],
    "belgium": ["French", "German"],
    "sweden": ["Swedish"],
    "united kingdom": ["English"],
    "uk": ["English"],
    "brazil": ["Portuguese"],
    "mexico": ["Spanish"],
    "méxico": ["Spanish"],
    "chile": ["Spanish"],
    "colombia": ["Spanish"],
    "argentina": ["Spanish"],
    "peru": ["Spanish"],
    "uruguay": ["Spanish"],
    "saudi arabia": ["Arabic"],
    "bahrain": ["Arabic"],
    "united arab emirates": ["Arabic"],
    "uae": ["Arabic"],
    "qatar": ["Arabic"],
    "egypt": ["Arabic"],
    "jordan": ["Arabic"],
    "kuwait": ["Arabic"],
    "oman": ["Arabic"],
    "israel": ["Hebrew"],
    "russia": ["Russian"],
    "russian federation": ["Russian"],
    "poland": ["Polish"],
    "czechia": ["Czech"],
    "czech republic": ["Czech"],
    "hungary": ["Hungarian"],
    "romania": ["Romanian"],
    "ukraine": ["Ukrainian"],
}

# Country coverage beyond the initial search markets. Languages with a
# reviewed vocabulary pack use local terms; all other ISO countries still get
# an English, country-scoped query through ``languages_for_search`` and the
# source finder instead of silently becoming an unscoped global search.
COUNTRY_LANGUAGES.update({
    # Europe
    "italy": ["Italian"], "finland": ["Finnish"],
    "norway": ["Norwegian"], "spain": ["Spanish"],
    "portugal": ["Portuguese"], "netherlands": ["Dutch"],
    "denmark": ["Danish"], "greece": ["Greek"],
    "türkiye": ["Turkish"], "turkey": ["Turkish"],
    "ireland": ["English"], "iceland": ["Icelandic"],
    "luxembourg": ["French", "German"],
    "liechtenstein": ["German"], "monaco": ["French"],
    "andorra": ["Spanish", "French"],
    "cyprus": ["Greek", "Turkish"], "malta": ["English"],
    "hong kong": ["Traditional Chinese"],
    "bulgaria": ["English"], "croatia": ["English"],
    "serbia": ["English"], "slovakia": ["Czech"],
    "slovenia": ["English"], "lithuania": ["English"],
    "latvia": ["English"], "estonia": ["English"],
    "moldova": ["Romanian"], "belarus": ["Russian"],
    "bosnia and herzegovina": ["English"],
    "montenegro": ["English"], "north macedonia": ["English"],
    "albania": ["English"], "georgia": ["English"],
    "armenia": ["English"], "azerbaijan": ["English"],
    # Americas
    "united states": ["English"], "canada": ["English", "French"],
    "costa rica": ["Spanish"], "panama": ["Spanish"],
    "ecuador": ["Spanish"], "bolivia": ["Spanish"],
    "paraguay": ["Spanish"], "venezuela": ["Spanish"],
    "guatemala": ["Spanish"], "honduras": ["Spanish"],
    "el salvador": ["Spanish"], "nicaragua": ["Spanish"],
    "dominican republic": ["Spanish"], "cuba": ["Spanish"],
    "puerto rico": ["Spanish", "English"],
    "haiti": ["French"], "suriname": ["Dutch"],
    # Asia and Oceania
    "india": ["Hindi"], "pakistan": ["English"], "iran": ["Persian"],
    "bangladesh": ["English"], "sri lanka": ["English", "Tamil"],
    "nepal": ["English"], "bhutan": ["English"],
    "maldives": ["English"], "taiwan": ["Traditional Chinese"],
    "macau": ["Chinese", "Portuguese"],
    "mongolia": ["English"], "kazakhstan": ["Russian"],
    "kyrgyzstan": ["Russian"], "tajikistan": ["Russian"],
    "uzbekistan": ["Russian"], "turkmenistan": ["Russian"],
    "australia": ["English"], "new zealand": ["English"],
    "fiji": ["English"], "papua new guinea": ["English"],
    # Middle East and Africa
    "morocco": ["Arabic", "French"], "algeria": ["Arabic", "French"],
    "tunisia": ["Arabic", "French"], "iraq": ["Arabic"],
    "lebanon": ["Arabic", "French"], "northern cyprus": ["Turkish"],
    "syria": ["Arabic"], "palestine": ["Arabic"],
    "yemen": ["Arabic"], "sudan": ["Arabic", "English"],
    "libya": ["Arabic"], "mauritania": ["Arabic", "French"],
    "south africa": ["English", "Afrikaans"], "nigeria": ["English", "Yoruba", "Hausa"],
    "kenya": ["English", "Swahili"], "ghana": ["English", "Hausa"],
    "uganda": ["English", "Swahili"], "tanzania": ["Swahili", "English"],
    "rwanda": ["English", "French", "Swahili"], "ethiopia": ["Amharic", "English"],
    "botswana": ["English"], "zambia": ["English"],
    "zimbabwe": ["English"], "namibia": ["English", "Afrikaans"],
    "mauritius": ["English", "French"], "seychelles": ["English", "French"],
    "senegal": ["French"], "côte d'ivoire": ["French"],
    "cameroon": ["French", "English"], "gabon": ["French"],
    "benin": ["French", "Yoruba"], "togo": ["French"],
    "burkina faso": ["French"], "mali": ["French"],
    "niger": ["French", "Hausa"], "madagascar": ["French"],
    "democratic republic of the congo": ["French", "Swahili"],
    "republic of the congo": ["French"],
    "angola": ["Portuguese"], "mozambique": ["Portuguese"],
    "cabo verde": ["Portuguese"], "guinea-bissau": ["Portuguese"],
})

ASEAN_LANGUAGE_LABELS = [
    "Chinese", "Thai", "Vietnamese", "Indonesian / Malay", "Filipino",
    "Khmer", "Lao", "Burmese", "Tamil", "Tetum", "Portuguese",
]

AFRICA_LANGUAGE_LABELS = [
    "English", "French", "Arabic", "Portuguese", "Swahili", "Afrikaans",
    "Amharic", "Yoruba", "Hausa",
]

SOURCE_LANGUAGE_OPTIONS = [
    "English + local", "Local language", "English", "Chinese", "Traditional Chinese", "Japanese",
    "Korean", "Thai", "Vietnamese", "Indonesian / Malay", "Filipino",
    "Khmer", "Lao", "Burmese", "Tamil", "Tetum", "Portuguese",
    "German", "French", "Swedish", "Spanish", "Arabic", "Hebrew",
    "Italian", "Finnish", "Norwegian", "Dutch", "Danish", "Greek",
    "Turkish", "Hindi", "Russian", "Polish", "Czech", "Hungarian",
    "Romanian", "Ukrainian", "Icelandic", "Persian", "Swahili", "Afrikaans", "Amharic",
    "Yoruba", "Hausa",
]

DEFAULT_LEARNED_TERMS_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "learned_roster_terms.csv")


def languages_for_search(selection: str, country: str) -> list[str]:
    """Resolve a UI selection into a stable, de-duplicated language list."""
    selection = str(selection or "English").strip()
    country_key = str(country or "").strip().lower()
    if country_key in {"asean", "southeast asia", "south-east asia"}:
        local = list(ASEAN_LANGUAGE_LABELS)
    elif country_key in {"africa", "pan-africa", "sub-saharan africa", "pan-african"}:
        local = list(AFRICA_LANGUAGE_LABELS)
    else:
        country_parts = [
            part.strip() for part in re.split(r"[;/]", country_key)
            if part.strip()
        ]
        # A comma normally separates multiple countries in this free-text
        # field. Preserve the reviewed alias "korea, south" as one value.
        if "," in country_key and country_key != "korea, south":
            country_parts = [
                part.strip() for part in country_key.split(",")
                if part.strip()
            ]
        local = []
        for part in country_parts or [country_key]:
            # Canonicalising here makes ISO codes and common aliases (KR,
            # Republic of Korea, Viet Nam) resolve identically everywhere.
            canonical = canonical_country(part).casefold()
            local.extend(COUNTRY_LANGUAGES.get(
                canonical, COUNTRY_LANGUAGES.get(part, [])))
        local = list(dict.fromkeys(local))

    # Preserve the old label used in saved Streamlit sessions and tests.
    if selection == "Bilingual":
        return ["English", "Chinese"]
    if selection == "English + local":
        return list(dict.fromkeys(["English", *local]))
    if selection == "Local language":
        return local or ["English"]
    if selection in LANGUAGE_PACKS:
        return [selection]
    return ["English"]


def vocabulary(language_labels: list[str], field: str) -> list[str]:
    """Return unique vocabulary entries for the requested language packs."""
    terms = []
    for label in language_labels:
        terms.extend(LANGUAGE_PACKS.get(label, {}).get(field, []))
    return list(dict.fromkeys(term for term in terms if term))


def compile_vocabulary(field: str, language_labels: list[str] | None = None) -> re.Pattern:
    """Compile a Unicode-safe vocabulary regex for the relevant languages."""
    terms = vocabulary(language_labels or list(LANGUAGE_PACKS), field)
    patterns = []
    for term in sorted(terms, key=len, reverse=True):
        escaped = re.escape(term)
        if re.fullmatch(r"[\w\s/&-]+", term, flags=re.UNICODE):
            escaped = rf"(?<!\w){escaped}(?!\w)"
        patterns.append(escaped)
    return re.compile("|".join(patterns), re.IGNORECASE)


def learned_roster_terms(path: Path | None = None,
                         language_labels: list[str] | None = None) -> list[str]:
    """Load approved labels, scoped to the source language when supplied."""
    path = Path(path or DEFAULT_LEARNED_TERMS_PATH)
    if not path.exists():
        return []
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            allowed = {str(value).casefold() for value in (language_labels or [])}
            return list(dict.fromkeys(
                re.sub(r"\s+", " ", str(row.get("Term", ""))).strip()
                for row in csv.DictReader(handle)
                if (str(row.get("Term", "")).strip()
                    and (not allowed
                         or not str(row.get("Language", "")).strip()
                         or str(row.get("Language", "")).casefold() in allowed))))
    except (OSError, csv.Error):
        return []


def append_learned_roster_term(term: str, language: str = "",
                               path: Path | None = None) -> bool:
    """Persist one verified, page-native link label for later searches."""
    path = Path(path or DEFAULT_LEARNED_TERMS_PATH)
    term = re.sub(r"\s+", " ", str(term or "")).strip(" |–—-:;")
    if (not term or len(term) > 120 or re.search(r"https?://", term, re.I)
            or term.casefold() in {
                value.casefold() for value in vocabulary(
                    list(LANGUAGE_PACKS), "roster")}):
        return False
    existing = {value.casefold() for value in learned_roster_terms(path)}
    if term.casefold() in existing:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["Term", "Language", "Approved"])
        if write_header:
            writer.writeheader()
        writer.writerow({
            "Term": term,
            "Language": str(language or "").strip(),
            "Approved": datetime.now().isoformat(timespec="seconds"),
        })
    return True
