"""Small human-readable directory guide; no authoritative project state."""


def project_readme(config):
    speakers = "\n".join("- %s：%s" % (row["id"], row["name"]) for row in config["speakers"])
    if config.get('storage_profile') == 'compact-v1':
        speakers = "\n".join("- %s：%s（内部标识 %s）" %
            (row['resource_dir'], row['name'], row['id']) for row in config['speakers'])
        return """Vocalis Studio 项目说明

info/project.json 是唯一项目识别入口；稳定项目ID不随目录改名改变。
请通过软件管理台词、模型配对、音轨和导出，勿手工合并内部索引。

模型/<说话人名称>：参考音频、数据集、训练产物与项目模型；外部引用保持原位置。
台词：导入原表及可复用的用户台词表。
语音/音频资产：已确认的不可变音轨；编辑记录保存在项目内部，剪辑按需渲染。
项目内部：权威状态、任务、编辑记录、处理缓存、日志和迁移证明。
旧生成原音频与历史仍保留供追溯；不会因目录精简重新生成或调整声音。

%s

说话人资源目录：
%s

音轨入轨后裁剪、撤销和导出不重新统一响度。迁移备份保留在项目相邻位置，
恢复前请核对迁移后新增成果；不要直接覆盖当前项目。
""" % (("初始制作语种保存在导出成品/all，其他语种保存在导出成品/<语种代码>/all。betty、rita、xiao906 按各语种已有分配规则复制。"
        if config['category'] == 'air' else
        "导出成品下的车组、无线电分别按七个角色和三个无线电类别组织，不按制作语言建立目录。"), speakers)
    return """Vocalis Studio 项目说明

project.json 是项目识别入口，项目 ID 不随目录改名而改变。
请使用软件打开项目；模型、音轨、台词和导出索引不要手工混并。

模型/<说话人ID>：参考音频、项目数据集、训练中间产物及最终项目模型。
外部模型、音频及标注仍引用外部位置；本项目不会自动复制或删除它们。
台词：导入原表及用户保存的台词表。
语音：生成原音频、已确认处理基底及按需渲染的剪辑。
导出成品：正式发布的声音文件。预览不是正式导出。
项目内部：权威状态索引、编辑记录、任务、缓存、备份及迁移证明。

%s

说话人目录与显示名称：
%s

裁剪以已确认的处理基底为准，不再次统一响度。请保留原音频和编辑记录。
迁移原目录会保留；恢复原位置前须检查新目录是否产生了新成果。
""" % (("空战台词、语音和成品按 zh / jp / en / ru 隔离。成品各语言下 all 保存全部正式导出；betty / rita / xiao906 仅预留，不自动分配。"
         if config["category"] == "air" else
         "陆战台词不按语言建容器，无内置默认台词。现有自由合成按说话人与任务保存；不推断车组或无线电游戏目录。生成语言仍由合成设置保存。"), speakers)
