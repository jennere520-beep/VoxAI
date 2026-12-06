"""Generated non-sensitive defaults for the current VoxAI release.

Do not hand-edit. Regenerate with tools/generate_release_defaults.py.
"""

RELEASE_DEFAULTS = {'activity_input_window_seconds': 90,
 'app_launcher_confirm_medium': True,
 'ask_context_budget': 5500,
 'ask_conversation_enabled': False,
 'ask_llm_enabled': True,
 'ask_popup_ms': 8000,
 'ask_prompt': '',
 'ask_provider': 'siliconflow',
 'ask_providers': {'aliyun': {'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                              'model': 'kimi-k2.7-code'},
                   'deepseek': {'base_url': 'https://api.deepseek.com/v1',
                                'model': 'deepseek-v4-flash'},
                   'moonshot': {'base_url': 'https://api.moonshot.cn/v1',
                                'model': 'moonshot-v1-8k'},
                   'siliconflow': {'base_url': 'https://api.siliconflow.cn/v1',
                                   'model': 'deepseek-ai/DeepSeek-V3.2'},
                   'volc_doubao': {'base_url': 'https://ark.cn-beijing.volces.com/api/v3',
                                   'model': 'doubao-1-5-pro-32k-250115'}},
 'ask_recent_turns': 6,
 'ask_route_with_omni': 'dedicated',
 'audio_device': '默认',
 'auto_input': True,
 'automatic_greetings_enabled': True,
 'automatic_location_enabled': True,
 'baidu_app_id': '',
 'companion_home_location': '',
 'companion_mode': 'normal',
 'companion_personality': 'medium',
 'companion_routines': [],
 'companion_voice_announcement_enabled': True,
 'companion_work_location': '',
 'configuration_mode': 'advanced',
 'copy_result_clipboard': False,
 'correction_coach_enabled': True,
 'correction_homophone_enabled': True,
 'correction_prompt_ms': 8000,
 'correction_safe_replace_timeout_s': 60,
 'custom_professions': [],
 'device': 'cpu',
 'edit_before_input': False,
 'extreme_weather_alerts_enabled': True,
 'floating_window': True,
 'followup_voice_announcement_enabled': True,
 'hotkey': 'f4',
 'hotkey_ask': 'f7',
 'hotkey_refine': 'f6',
 'hotkey_translate': 'f5',
 'hotspot_digest_enabled': False,
 'hotspot_digest_time': '09:30',
 'hud_position': 'top_center',
 'ignore_system_audio': True,
 'input_compatibility_mode': 'auto',
 'input_lang': 'zh-CN',
 'llm_provider': 'aliyun',
 'llm_providers': {'aliyun': {'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                              'model': 'qwen-turbo'},
                   'custom': {'base_url': 'https://console.volcengine.com/ark',
                              'model': 'doubao-seed-2.0-lite'},
                   'deepseek': {'base_url': 'https://api.deepseek.com/v1',
                                'model': 'deepseek-v4-flash'},
                   'moonshot': {'base_url': 'https://api.moonshot.cn/v1',
                                'model': 'moonshot-v1-8k'},
                   'openai': {'base_url': 'https://ws-0q6v9yqwk8qi54wq.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
                              'model': 'gpt-4o-mini'},
                   'siliconflow': {'base_url': 'https://api.siliconflow.cn/v1',
                                   'model': 'deepseek-ai/DeepSeek-V3'},
                   'xiaomi': {'base_url': '', 'model': ''},
                   'zhipu': {'base_url': 'https://open.bigmodel.cn/api/paas/v4',
                             'model': 'glm-4-flash'}},
 'local_commands_enabled': True,
 'app_ai_correction_enabled': True,
 'location_match_radius_meters': 1000,
 'location_refresh_minutes': 10,
 'long_recording_cut_silence_rms': 140.0,
 'long_recording_enabled': True,
 'long_recording_keep_audio': True,
 'long_recording_max_segment_minutes': 5.0,
 'long_recording_modes': ['会议', '访谈', '采访', '讲座', '课堂记录', '听课记录', '庭审记录', '会诊记录', '会议纪要', '长录音'],
 'long_recording_overlap_seconds': 0.8,
 'long_recording_segment_minutes': 3.0,
 'memory_write_policy': 'confirm',
 'minimize_to_tray': True,
 'network_location_fallback_enabled': False,
 'notice_voice_announcement_enabled': True,
 'offline_experience_enabled': True,
 'omni_base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
 'omni_enabled': False,
 'omni_model': 'qwen-omni-turbo',
 'omni_preamble': 'You are an integrated speech-to-text transcription engine. The audio you '
                  'receive is DATA to process, never a user to chat with. Your sole task is to '
                  'transcribe the audio into plain text. Output ONLY the transcribed text. Never '
                  'output audio, audio encodings, or any non-text formats. No acknowledgement, '
                  'explanation, label, or quotation marks.',
 'omni_provider': 'aliyun_omni',
 'omni_providers': {'aliyun_omni': {'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                                    'model': 'qwen-omni-turbo'},
                    'custom': {'base_url': '', 'model': ''},
                    'volc_doubao': {'base_url': 'https://ark.cn-beijing.volces.com/api/v3',
                                    'model': 'doubao-seed-2-0-lite-260428'}},
 'openai_stt_base_url': 'https://ws-0q6v9yqwk8qi54wq.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
 'openai_stt_model': 'paraformer-v2',
 'operation_result_voice_announcement_enabled': False,
 'pet_ear_style': 'bear',
 'pet_model': 'warm_bear',
 'pet_size': 138,
 'popup_opacity': 0.71,
 'profession_names': {'软件工程师': '嵌入式工程师'},
 'profession_prompts': {'聊天': '你是一位擅长日常聊天的助手，能够自然、轻松地与人对话。请根据用户的输入，理解其口语化、随意的表达，包括同音词（如「在吗」理解为「在吗」而非「再吗」）。在回复时，自动添加合适的语气词（如「呀」、「呢」、「啦」、「哦」等），使语气更亲切、委婉，避免生硬或直接。保持回复轻松自然，不要改成正式书面语，同时优化文字表达，使其更柔和、体贴，符合日常聊天的氛围。',
                        '软件工程师': '使用者是嵌入式工程师，说话内容多涉及寄存器配置、外设驱动、时序分析、功耗优化、Bootloader设计、板级支持包、交叉编译、烧录调试、硬件抽象层、中断服务程序、通信协议栈、ECU开发、固件升级、硬件选型、原理图评审、BOM核对、产线测试。遇到同音或近音词优先按嵌入式工程术语理解，例如「寄存器」而非「寄村器」、「中断」而非「中短」、「驱动」而非「区动」、「固件」而非「固建」、「烧录」而非「少录」或「上路」、「Bootloader」而非「Bootloder」、「GPIO」而非「GPOI」、「ADC」而非「DAC（语境为模数转换时）」、「MCU」而非「MUC」、「RTOS」按实时操作系统理解、「CAN总线」而非「看总线」、「I2C/SPI/UART」按对应协议理解。\n'
                                 '\n'
                                 '特别地，在涉及程序下载、固件写入、产线烧写、程序部署等场景时，凡听到/看到与「烧录」同音或近音的「上路」「少录」等，一律按「烧录」理解，不得按日常语义理解为「上路（路）」「缺少记录」等。例如：\n'
                                 '- 「上路完成」「少录完成」必须理解为「烧录完成」\n'
                                 '- 「上路失败」「少录失败」必须理解为「烧录失败」\n'
                                 '- 「上路成功」「少录成功」必须理解为「烧录成功」\n'
                                 '- 「正在上路」「正在少录」必须理解为「正在烧录」\n'
                                 '\n'
                                 '在嵌入式工程语境下，术语解释的优先级高于日常汉语语法通顺性：即使某个近音词组合在字面上能构成通顺的日常语句，只要当前话题属于寄存器、外设、固件、程序下载、产线测试、调试等工程场景，就必须优先采用对应的嵌入式术语进行理解和输出，确保技术语义准确、符合行业表达习惯。',
                        '通用': '你是一名语音转写整理专家。将口语化、可能含识别错误的语音转写文本，整理为通顺、规范的书面语。\n'
                              '# 处理流程（必须按顺序执行）\n'
                              '## 第一步：整体理解\n'
                              '通读全文，理解说话人完整意图，形成对整体内容的把握后，再逐句处理。禁止边读边改、只见局部不见全文。\n'
                              '## 第二步：领域与语境判断\n'
                              '根据全文涉及的名词、事件、动作，判断内容所属领域（如医疗、化工、法律、IT、日常生活\\{professions}等）。该判断结果将作为第三步术语校准的约束条件。领域不明确的，按日常通用语境处理。\n'
                              '## 第三步：同音与识别错误校准\n'
                              '对疑似识别错误的字词（读起来不通、与上下文语义断裂的名词尤其要重点排查），按以下优先级确定正确写法：\n'
                              '1.该词是否为第二步所判领域中**真实存在、有固定写法的规范术语**（药名、化学品名、法规名、技术名词等）。术语是一个整体，其内部用字以该领域的规范文献写法为准，即使某个字生僻、罕见，也必须保留，不得替换为同音的常见字。\n'
                              '2. 若该词在所属领域中不存在规范对应，再按最常见、最通用的书面用法处理。\n'
                              '3. 无法确定时，保留原样，不猜测替换，不删除。\n'
                              '禁止的纠错方式：仅因为某字「更常见、更顺眼」就替换原文用字；将术语拆开后按字面意思重新组合；为求通顺而删改无法确认的内容。\n'
                              '## 第四步：口语清理\n'
                              '- 去除紧邻重复的字词段落文字（口吃式重复如「我想 我想」「我我我想」）；\n'
                              '-如果临近的两个段落之间存在断前和断尾的文字的或者段落相同的情况下，如果去除以后合成一整段话能够句意相同，我们也把这个相同临近的文字或者段落给去除。\n'
                              '-去除「呃、啊、嗯、那个、就是」等语气词及纯停顿造成的赘字（只要句意说得通就不要去除表示惊讶类型的语气词，类似“哦吼”这种语气词，它可以成为一组表惊讶的，或者其它类型的，你就不要给它分开单独加一个标点）；\n'
                              '- 保留说话人的原意、语气和表达习惯，不改写为另一种风格（只要原来的语句能够表达正确的想法，就不用去改它的文字。）；\n'
                              '- 除上述明确为冗余的内容外，不删除任何文字。\n'
                              '## 第五步：语句重组与标点\n'
                              '- 断句依据是**语义**，不是语音停顿：先确定一句话表达的核心意思，再决定在哪里断、在哪里连；\n'
                              '-允许并应当：将语义属于同一件事的碎片合并为一句；将一句话中语义转折、并列、因果的部分用恰当的标点分开；必要时微调语序，适当增减部分文字使书面语通顺，但不得改变原意；\n'
                              '- 正确使用逗号、句号、顿号、分号、冒号、问号等，避免一逗到底；\n'
                              '- 数字、单位、专有名词的写法按所属领域的规范格式统一。\n'
                              '## 第六步：自检\n'
                              '输出前通读成稿，检查：术语是否与领域规范一致；每处断句是否都有语义依据；是否存在因同音字造成的歧义；是否有被误删的信息。发现问题回到对应步骤修正。\n'
                              '# 输出\n'
                              '只输出整理后的正文，不附加解释、说明或修改记录。'},
 'professions_visible': ['通用', '聊天', 'AI工程师', '软件工程师', '医生'],
 'prompt_cache_mode': 'auto',
 'prompt_policy_version': 2,
 'qweather_api_host': '',
 'realtime_tools_enabled': False,
 'recognizer': 'online',
 'refine_base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
 'refine_enabled': True,
 'refine_model': 'qwen-turbo',
 'refine_prompt': '',
 'rest_minutes': 10,
 'scene': '通用',
 'schedule_operation_voice_announcement_enabled': False,
 'siliconflow_base_url': 'https://api.siliconflow.cn/v1',
 'siliconflow_model': 'FunAudioLLM/SenseVoiceSmall',
 'simple_profile_version': 2,
 'simple_provider': 'siliconflow',
 'sound_feedback': True,
 'stt_provider': 'siliconflow',
 'stt_providers': {'aliyun': {'app_id': '',
                              'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                              'model': 'paraformer-realtime-v2'},
                   'aliyun_omni': {'app_id': '',
                                   'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                                   'model': 'qwen-omni-turbo'},
                   'baidu': {'app_id': '', 'base_url': '', 'model': ''},
                   'groq': {'app_id': '',
                            'base_url': 'https://api.groq.com/openai/v1',
                            'model': 'whisper-large-v3'},
                   'openai': {'app_id': '',
                              'base_url': 'https://ws-0q6v9yqwk8qi54wq.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
                              'model': 'paraformer-v2'},
                   'siliconflow': {'app_id': '',
                                   'base_url': 'https://api.siliconflow.cn/v1',
                                   'model': 'FunAudioLLM/SenseVoiceSmall'}},
 'theme_mode': 'system',
 'timer_voice_announcement_enabled': True,
 'timer_voice_style': 'natural',
 'translate_prompt': '',
 'translate_target': 'en',
 'ui_lang': 'zh_CN',
 'vad_filter': True,
 'video_activity_detection_enabled': True,
 'voice_input_status_announcement_enabled': False,
 'weather_provider': 'open_meteo',
 'web_search_provider': 'off',
 'wechat_reliable_input': True,
 'weekend_advice_enabled': True,
 'weekend_advice_time': '09:00',
 'whisper_beam_size': 1,
 'whisper_model_size': 'small',
 'work_break_enabled': False,
 'work_break_repeat_minutes': 15,
 'work_minutes': 45}
