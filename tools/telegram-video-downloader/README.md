# Telegram Video Downloader

ទាញយកវីដេអូពី Telegram Private Group ឬ Channel ដែលគណនីរបស់អ្នកជាសមាជិក៖ ម្តងមួយ ម្តងច្រើន ឬទាំងអស់។

## ដំឡើង

ត្រូវការ Python 3.9 ឡើងទៅ។ ដំណើរការក្នុង Folder នេះ៖

```bash
python -m pip install -r requirements.txt
```

យក `api_id` និង `api_hash` ពី <https://my.telegram.org> → **API development tools**។

## ប្រើ

```bash
python tg_video.py
```

លើកដំបូង វាសួរ `api_id`, `api_hash`, លេខទូរស័ព្ទ និងលេខកូដ Login។ បន្ទាប់មកជ្រើស Group រួចវាយ៖

| វាយ | លទ្ធផល |
|---|---|
| `3` | ទាញយកវីដេអូលេខ 3 តែមួយ |
| `1,4,7-10` | ទាញយកវីដេអូដែលបានជ្រើស |
| `all` | ទាញយកទាំងអស់ |
| `n` / `p` | ទំព័របន្ទាប់ / ទំព័រមុន |
| `b` | ថយក្រោយ |

ប្រើដោយមិនចូល Menu៖

```bash
python tg_video.py --link https://t.me/c/1234567890/55
python tg_video.py --group "ឈ្មោះ Group"
python tg_video.py --group "ឈ្មោះ Group" --pick 1,4,7-10
python tg_video.py --group "ឈ្មោះ Group" --all --out D:/Videos
```

## គួរដឹង

- វីដេអូរក្សាទុកក្នុង `downloads/<ឈ្មោះ Group>/`។
- បើដាច់អ៊ីនធឺណិត ឬចុច Ctrl+C សូមដំណើរការម្តងទៀត។ វាបន្តពី File `.part` ហើយរំលងវីដេអូដែលមានរួច។
- Group ដែល Admin បិទការ Save content មិនអាចទាញយកបានទេ លើកលែងតែអ្នកជាម្ចាស់ Group។
- `~/.tg-video-downloader/` ផ្ទុក Session Login។ អ្នកណាបាន File នេះ អាចចូលគណនី Telegram របស់អ្នក។ កុំចែករំលែកវា។ ប្រើ `--logout` ដើម្បីចាកចេញ។

## Test

```bash
python -m pip install pytest
python -m pytest
```
