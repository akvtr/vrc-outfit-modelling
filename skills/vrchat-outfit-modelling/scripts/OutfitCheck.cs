// Dresses an avatar with Modular Avatar, builds a processed copy, audits bones/Animator/Constraints/PhysBones,
// and renders poses. Copy into Assets/Editor of a disposable copy of the avatar's project, then run:
//   Unity.exe -batchmode -quit -projectPath PROJECT -logFile LOG -executeMethod OutfitCheck.Run
//     -avatar Assets/.../Avatar.prefab -outfit Assets/.../Outfit.fbx [-extra Assets/.../Shorts.fbx]
//     [-texture Assets/.../Color.png | -textures Top=Assets/.../Top_Color.png,Jacket=Assets/.../Jacket_Color.png]
//     -body Body_base -keys A,B [-keyPrefix TShirt_] -hide X_OFF -disable Bra -outDir DIR
//     [-target PC|MOBILE] [-shader lilToon|VRChat/Mobile/Toon Lit|Standard] [-cull back|off]
//     [-restPose T|A] [-aPoseAngle 35] [-materialPreset Assets/.../preset.json]
//     [-fullView 0] [-closeView 0] [-ownRoots CapeRoot,SkirtRoot] [-toggleCheck 1] [-hideParts Jacket,Ribbon]
//     [-colorSize 2048] [-mapSize 2048] [-bsNormals none|calc|import] [-play 1] [-keepAnimator 0|1]
//
// Passing an FBX to -outfit builds its Prefab and quick Materials in a new folder under
// Assets/OutfitCheck_Generated on every run, so hand-tuned assets beside the FBX are never replaced.
//
// Key improvements for general-purpose verification:
// - Recursive transform lookup (supports nested Body/Garment hierarchies, not only direct children).
// - Camera framing derived dynamically from garment bounds (overridable via -fullView / -closeView).
// - Default backface culling (-cull back) so flipped normals are never hidden; pass -cull off for two-sided cloth.
// - Supports A-pose avatars (-restPose A -aPoseAngle 35) and non-lilToon/Mobile shaders (-shader).
// - Audits Animator Write Defaults consistency, layer property conflicts, EX Parameter bit budget (<=256),
//   Constraint dependency cycles / Mobile Unity-Constraint bans, and PhysBone counts + Play Mode oscillation.
// - Companion maps beside X_Color.png: _Normal, _ShadowColor, _AO, _MatCapMask+_MatCap (or legacy _Foil+_FoilMatCap),
//   optional _Knit, and optional _OutlineWidthMask.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using nadena.dev.modular_avatar.core;
using nadena.dev.ndmf;
using UnityEditor;
using UnityEditor.Animations;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.Animations;
using VRC.SDK3.Avatars.Components;
using VRC.SDK3.Avatars.ScriptableObjects;
using VRC.SDK3.Dynamics.PhysBone.Components;
using VRC.Dynamics;
using Object = UnityEngine.Object;

public static class OutfitCheck
{
    private const float PositionTolerance = 0.0005f;
    private const float AngleTolerance = 0.5f;
    private const int ImageSize = 1400;
    private const int CullOff = 0;
    private const int CullBack = 2;
    private const int DefaultColorSize = 2048;
    private const int DefaultMapSize = 2048;
    private const int KnitTextureSize = 512;
    private const float KnitTiling = 18;
    private const float KnitStrength = 0.35f;
    private const string ColorSuffix = "_Color.png";
    private const string GeneratedRoot = "OutfitCheck_Generated";
    private const int MaxExParameterBits = 256;
    private const float OscillationDegThreshold = 3.5f;

    [Serializable]
    private class MaterialPreset
    {
        public float[] shadowColor = { 0.78f, 0.76f, 0.84f, 1.0f };
        public float[] shadow2ndColor = { 0.68f, 0.68f, 0.78f, 1.0f };
        public float[] rimColor = { 0.85f, 0.85f, 0.90f, 0.25f };
        public float[] outlineColor = { 0.45f, 0.45f, 0.50f, 1.0f };
        public float[] shadowBorderColor = { 0.75f, 0.60f, 0.65f, 1.0f };
        public float shadowStrength = 0.5f;
        public float shadowBorder = 0.45f;
        public float shadowBlur = 0.12f;
        public float shadow2ndBorder = 0.15f;
        public float shadow2ndBlur = 0.20f;
        public float outlineWidth = 0.06f;
        public float knitTiling = KnitTiling;
        public float knitStrength = KnitStrength;
        public float matCapBlend = 0.85f;
    }

    private static readonly List<string> Problems = new List<string>();
    private static MaterialPreset _preset = new MaterialPreset();
    private static string _generatedFolder;

    private static Color ToColor(float[] c, Color fallback)
    {
        if (c == null || c.Length < 3) return fallback;
        return new Color(c[0], c[1], c[2], c.Length > 3 ? c[3] : 1f);
    }

    private static string Argument(string name, string fallback = "")
    {
        var arguments = Environment.GetCommandLineArgs();
        var index = Array.IndexOf(arguments, "-" + name);
        return index >= 0 && index + 1 < arguments.Length ? arguments[index + 1] : fallback;
    }

    private static int IntArgument(string name, int fallback) =>
        int.TryParse(Argument(name), out var parsed) && parsed > 0 ? parsed : fallback;

    private static float FloatArgument(string name, float fallback) =>
        float.TryParse(Argument(name), System.Globalization.NumberStyles.Float,
            System.Globalization.CultureInfo.InvariantCulture, out var parsed) ? parsed : fallback;

    private static string[] List(string name) =>
        Argument(name).Split(',').Where(value => value.Length > 0).ToArray();

    private static Dictionary<string, string> TextureMap()
    {
        var map = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var entry in List("textures"))
        {
            var split = entry.IndexOf('=');
            if (split > 0 && split + 1 < entry.Length)
                map[entry.Substring(0, split).Trim()] = entry.Substring(split + 1).Trim();
        }
        return map;
    }

    private static Transform FindTransform(Transform root, string pathOrName)
    {
        if (string.IsNullOrEmpty(pathOrName)) return null;
        var direct = root.Find(pathOrName);
        if (direct != null) return direct;
        var matches = root.GetComponentsInChildren<Transform>(true).Where(t => t.name == pathOrName).ToArray();
        if (matches.Length == 1) return matches[0];
        if (matches.Length > 1)
            Problem("ambiguous transform name '" + pathOrName + "' (" + matches.Length + " matches); pass full relative path");
        return null;
    }

    private static void LoadMaterialPreset()
    {
        _preset = new MaterialPreset();
        var presetPath = Argument("materialPreset");
        if (string.IsNullOrEmpty(presetPath) || !File.Exists(presetPath)) return;
        try
        {
            JsonUtility.FromJsonOverwrite(File.ReadAllText(presetPath), _preset);
            Report("PRESET loaded " + presetPath);
        }
        catch (Exception ex)
        {
            Problem("failed to parse -materialPreset " + presetPath + ": " + ex.Message);
        }
    }

    // CreateFolder picks an unused name, so each run keeps the assets of every earlier run.
    private static string GeneratedPath(string fileName)
    {
        if (string.IsNullOrEmpty(_generatedFolder))
        {
            var root = "Assets/" + GeneratedRoot;
            if (!AssetDatabase.IsValidFolder(root)) AssetDatabase.CreateFolder("Assets", GeneratedRoot);
            var name = Path.GetFileNameWithoutExtension(Argument("outfit"));
            _generatedFolder = AssetDatabase.GUIDToAssetPath(AssetDatabase.CreateFolder(root, name));
            if (string.IsNullOrEmpty(_generatedFolder)) throw new IOException("Failed to create a folder in " + root);
            Report("GENERATED " + _generatedFolder);
        }
        // Parts and -extra outfits can share a name within one run.
        return AssetDatabase.GenerateUniqueAssetPath(_generatedFolder + "/" + fileName);
    }

    private static void Report(string text) => Debug.Log("OUTFIT " + text);

    private static void Problem(string text)
    {
        Problems.Add(text);
        Report("PROBLEM " + text);
    }

    public static void Run()
    {
        Problems.Clear();
        _generatedFolder = null;
        LoadMaterialPreset();
        var play = Argument("play") == "1";
        var keepAnimator = Argument("keepAnimator") == "1";
        var targetPlatform = Argument("target", "PC").ToUpperInvariant();
        if (play && Environment.GetCommandLineArgs().Contains("-quit"))
            throw new ArgumentException("Remove -quit so Play Mode can finish");
        var outDir = Argument("outDir");
        Directory.CreateDirectory(outDir);
        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        var avatarAsset = AssetDatabase.LoadAssetAtPath<GameObject>(Argument("avatar"));
        if (avatarAsset == null) throw new Exception("Avatar prefab not found: " + Argument("avatar"));
        var avatar = Object.Instantiate(avatarAsset);
        avatar.name = "Avatar";
        avatar.transform.SetPositionAndRotation(Vector3.zero, Quaternion.identity);

        var bodyTf = FindTransform(avatar.transform, Argument("body"));
        if (bodyTf == null) throw new Exception("Body transform not found: " + Argument("body"));
        var body = bodyTf.GetComponent<SkinnedMeshRenderer>();
        if (body == null) throw new Exception("Body transform has no SkinnedMeshRenderer: " + Argument("body"));

        foreach (var name in List("disable"))
        {
            var tf = FindTransform(avatar.transform, name);
            if (tf != null) tf.gameObject.SetActive(false);
            else Report("NOTE -disable target not found: " + name);
        }
        foreach (var name in List("hide")) SetKey(body, name, 100);

        var outfitPath = Argument("outfit");
        var prefab = outfitPath.EndsWith(".prefab", StringComparison.OrdinalIgnoreCase);
        var outfit = prefab
            ? (GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(outfitPath), avatar.transform)
            : Dress(avatar, outfitPath, new Color(0.25f, 0.42f, 0.72f), Argument("texture"), TextureMap(), targetPlatform);
        var cloths = outfit.GetComponentsInChildren<SkinnedMeshRenderer>(true);
        if (cloths.Length == 0) throw new Exception("Outfit contains no SkinnedMeshRenderer: " + outfitPath);
        if (!prefab)
        {
            Synchronize(cloths, body, List("keys"), Argument("keyPrefix"));
            PrefabUtility.SaveAsPrefabAsset(outfit, GeneratedPath(Path.GetFileNameWithoutExtension(outfitPath) + ".prefab"));
        }
        foreach (var path in List("extra")) Dress(avatar, path, new Color(0.12f, 0.12f, 0.14f), "", null, targetPlatform);
        var ownBones = CompareBones(outfit, cloths);

        var clothNames = cloths.Select(c => c.name).ToArray();
        var clothSet = new HashSet<string>(clothNames);
        var source = avatar;
        avatar = Object.Instantiate(source);
        source.SetActive(false);
        AvatarProcessor.ProcessAvatar(avatar);
        var built = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true)
            .Where(r => clothSet.Contains(r.name)).ToArray();
        if (built.Length != clothNames.Length)
            Problem("built SkinnedMeshRenderer count mismatch: expected " + clothNames.Length + " got " + built.Length);
        var builtBodyTf = FindTransform(avatar.transform, Argument("body"));
        body = builtBodyTf != null
            ? builtBodyTf.GetComponent<SkinnedMeshRenderer>()
            : avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).First(r => r.name == Argument("body"));

        CheckBuilt(avatar, built, body, targetPlatform);
        CheckAnimatorAndParameters(avatar, built, body);
        CheckConstraints(avatar, targetPlatform);
        CheckOwnBones(avatar, built, ownBones, play, targetPlatform);
        Render(avatar, built, body, outDir);
        if (!play || Problems.Count != 0) { Finish(); return; }

        Object.DestroyImmediate(source);
        var anim = avatar.GetComponent<Animator>();
        if (anim != null && !keepAnimator) anim.enabled = false;
        var scenePath = AssetDatabase.GenerateUniqueAssetPath("Assets/OutfitCheck.unity");
        if (!EditorSceneManager.SaveScene(EditorSceneManager.GetActiveScene(), scenePath))
            throw new IOException("Failed to save " + scenePath);
        SessionState.SetString(PlayKey, string.Join(",", clothNames));
        EditorApplication.EnterPlaymode();
    }

    private static void Finish()
    {
        Report(Problems.Count == 0 ? "RESULT ok" : "RESULT " + Problems.Count + " problems");
        EditorApplication.Exit(Problems.Count == 0 ? 0 : 2);
    }

    private static void SetKey(SkinnedMeshRenderer renderer, string name, float value)
    {
        var index = renderer.sharedMesh.GetBlendShapeIndex(name);
        if (index < 0) Problem("missing Shape Key " + name + " on " + renderer.name);
        else renderer.SetBlendShapeWeight(index, value);
    }

    private static int FindClothKeyIndex(SkinnedMeshRenderer cloth, string key, string prefix)
    {
        var prefixed = cloth.sharedMesh.GetBlendShapeIndex(prefix + key);
        return prefixed >= 0 ? prefixed : cloth.sharedMesh.GetBlendShapeIndex(key);
    }

    private static ModelImporterNormals ParseBlendShapeNormals()
    {
        switch (Argument("bsNormals", "none").ToLowerInvariant())
        {
            case "calc": return ModelImporterNormals.Calculate;
            case "import": return ModelImporterNormals.Import;
            default: return ModelImporterNormals.None;
        }
    }

    private static Shader ResolveShader(string targetPlatform, bool withOutline)
    {
        var requested = Argument("shader");
        if (!string.IsNullOrEmpty(requested))
        {
            var explicitShader = Shader.Find(requested);
            if (explicitShader != null) return explicitShader;
            Report("NOTE requested shader not found: " + requested + "; falling back");
        }
        if (targetPlatform == "MOBILE")
        {
            return Shader.Find("VRChat/Mobile/Toon Lit")
                   ?? Shader.Find("VRChat/Mobile/Standard Lite")
                   ?? Shader.Find("Standard");
        }
        var lil = Shader.Find(withOutline ? "Hidden/lilToonOutline" : "lilToon") ?? Shader.Find("lilToon");
        return lil ?? Shader.Find("Standard");
    }

    private static Material CreateOutfitMaterial(string assetPath, Color color, string texture, string targetPlatform)
    {
        var shader = ResolveShader(targetPlatform, !string.IsNullOrEmpty(texture));
        var material = new Material(shader) { color = color };
        var isLil = shader.name.IndexOf("lilToon", StringComparison.OrdinalIgnoreCase) >= 0;
        var cullMode = Argument("cull", "back").Equals("off", StringComparison.OrdinalIgnoreCase) ? CullOff : CullBack;
        if (material.HasProperty("_Cull")) material.SetInt("_Cull", cullMode);
        if (isLil && material.HasProperty("_UseShadow")) material.SetFloat("_UseShadow", 1);
        if (!string.IsNullOrEmpty(texture)) ApplyStyle(material, texture, isLil);
        AssetDatabase.CreateAsset(material, assetPath);
        return material;
    }

    private static GameObject Dress(GameObject avatar, string path, Color color, string texture,
                                    Dictionary<string, string> perPartTextures, string targetPlatform)
    {
        var importer = (ModelImporter)AssetImporter.GetAtPath(path);
        var bsNormals = ParseBlendShapeNormals();
        var configured = importer.isReadable && !importer.importCameras && !importer.importLights
                         && !importer.importAnimation && importer.importBlendShapeNormals == bsNormals;
        importer.isReadable = true;
        importer.importCameras = importer.importLights = importer.importAnimation = false;
        importer.importBlendShapeNormals = bsNormals;
        if (!configured) importer.SaveAndReimport();
        var outfit = (GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(path));
        outfit.transform.SetParent(avatar.transform, false);

        var renderers = outfit.GetComponentsInChildren<SkinnedMeshRenderer>(true);
        string MaterialPath() => GeneratedPath(Path.GetFileNameWithoutExtension(path) + ".mat");
        if (perPartTextures != null && perPartTextures.Count > 0)
        {
            var fallback = !string.IsNullOrEmpty(texture)
                ? CreateOutfitMaterial(MaterialPath(), color, texture, targetPlatform)
                : null;
            foreach (var renderer in renderers)
            {
                Material mat;
                if (perPartTextures.TryGetValue(renderer.name, out var partTex))
                {
                    mat = CreateOutfitMaterial(GeneratedPath(renderer.name + ".mat"), color, partTex, targetPlatform);
                }
                else
                {
                    fallback = fallback ?? CreateOutfitMaterial(MaterialPath(), color, "", targetPlatform);
                    mat = fallback;
                }
                renderer.sharedMaterials = renderer.sharedMaterials.Select(_ => mat).ToArray();
            }
        }
        else
        {
            var material = CreateOutfitMaterial(MaterialPath(), color, texture, targetPlatform);
            foreach (var renderer in renderers)
                renderer.sharedMaterials = renderer.sharedMaterials.Select(_ => material).ToArray();
        }

        SetupOutfitMethod().Invoke(null, new object[] { outfit });
        var merge = outfit.GetComponentInChildren<ModularAvatarMergeArmature>();
        if (merge == null) throw new Exception("Setup Outfit did not add Merge Armature to " + path);
        Report("SETUP " + outfit.name + " parts " + renderers.Length + " target '" + merge.mergeTarget.referencePath
               + "' prefix '" + merge.prefix + "' suffix '" + merge.suffix + "'");
        return outfit;
    }

    private static void ApplyStyle(Material material, string path, bool isLil)
    {
        var colorSize = IntArgument("colorSize", DefaultColorSize);
        var texture = LoadTexture(path, true, false, colorSize);
        material.color = Color.white;
        if (material.HasProperty("_MainTex")) material.SetTexture("_MainTex", texture);
        if (!isLil) return;

        material.SetColor("_ShadowColor", ToColor(_preset.shadowColor, Color.gray));
        material.SetColor("_Shadow2ndColor", ToColor(_preset.shadow2ndColor, Color.gray));
        material.SetFloat("_ShadowStrength", _preset.shadowStrength);
        material.SetFloat("_ShadowBorder", _preset.shadowBorder);
        material.SetFloat("_ShadowBlur", _preset.shadowBlur);
        material.SetFloat("_Shadow2ndBorder", _preset.shadow2ndBorder);
        material.SetFloat("_Shadow2ndBlur", _preset.shadow2ndBlur);
        material.SetFloat("_UseRim", 1);
        material.SetColor("_RimColor", ToColor(_preset.rimColor, new Color(0.85f, 0.85f, 0.9f, 0.25f)));
        material.SetFloat("_RimBorder", 0.45f);
        material.SetFloat("_RimBlur", 0.25f);
        material.SetFloat("_RimFresnelPower", 4);
        material.SetFloat("_RimShadowMask", 0.5f);
        if (material.HasProperty("_OutlineTex")) material.SetTexture("_OutlineTex", texture);
        if (material.HasProperty("_OutlineColor")) material.SetColor("_OutlineColor", ToColor(_preset.outlineColor, Color.gray));
        if (material.HasProperty("_OutlineWidth")) material.SetFloat("_OutlineWidth", _preset.outlineWidth);
        if (material.HasProperty("_OutlineFixWidth")) material.SetFloat("_OutlineFixWidth", 0.3f);
        if (path.EndsWith(ColorSuffix)) ApplyMaps(material, path.Substring(0, path.Length - ColorSuffix.Length));
    }

    private static Texture2D LoadTexture(string path, bool isColor, bool isNormal, int maxSize)
    {
        var importer = AssetImporter.GetAtPath(path) as TextureImporter;
        if (importer == null) return null;
        importer.textureType = isNormal ? TextureImporterType.NormalMap : TextureImporterType.Default;
        importer.sRGBTexture = isColor;
        importer.maxTextureSize = maxSize;
        importer.mipmapEnabled = importer.streamingMipmaps = true;
        importer.textureCompression = TextureImporterCompression.CompressedHQ;
        AssetDatabase.WriteImportSettingsIfDirty(path);
        AssetDatabase.ImportAsset(path);
        return AssetDatabase.LoadAssetAtPath<Texture2D>(path);
    }

    private static void ApplyMaps(Material material, string stem)
    {
        var colorSize = IntArgument("colorSize", DefaultColorSize);
        var mapSize = IntArgument("mapSize", DefaultMapSize);

        var normal = LoadTexture(stem + "_Normal.png", false, true, mapSize);
        if (normal != null)
        {
            material.SetFloat("_UseBumpMap", 1);
            material.SetTexture("_BumpMap", normal);
        }
        var knit = LoadTexture(stem + "_Knit.png", false, true, KnitTextureSize);
        if (knit != null)
        {
            material.SetFloat("_UseBump2ndMap", 1);
            material.SetTexture("_Bump2ndMap", knit);
            material.SetTextureScale("_Bump2ndMap", Vector2.one * _preset.knitTiling);
            material.SetFloat("_Bump2ndScale", _preset.knitStrength);
        }
        var shadow = LoadTexture(stem + "_ShadowColor.png", true, false, colorSize);
        if (shadow != null)
        {
            material.SetTexture("_ShadowColorTex", shadow);
            material.SetTexture("_Shadow2ndColorTex", shadow);
            material.SetColor("_ShadowColor", Color.white);
            material.SetColor("_Shadow2ndColor", ToColor(_preset.shadow2ndColor, Color.gray));
            material.SetColor("_ShadowBorderColor", ToColor(_preset.shadowBorderColor, Color.gray));
            material.SetFloat("_ShadowBorderRange", 0.05f);
            material.SetFloat("_ShadowStrength", 0.85f);
            material.SetFloat("_RimBlur", 0.55f);
            material.SetFloat("_RimNormalStrength", 0.4f);
        }
        var occlusion = LoadTexture(stem + "_AO.png", false, false, mapSize);
        if (occlusion != null) material.SetTexture("_ShadowBorderMask", occlusion);
        var outlineMask = LoadTexture(stem + "_OutlineWidthMask.png", false, false, mapSize);
        if (outlineMask != null && material.HasProperty("_OutlineWidthMask"))
            material.SetTexture("_OutlineWidthMask", outlineMask);

        // Support generalized _MatCapMask + _MatCap as well as legacy _Foil + _FoilMatCap.
        var maskTex = LoadTexture(stem + "_MatCapMask.png", false, false, mapSize)
                      ?? LoadTexture(stem + "_Foil.png", false, false, mapSize);
        var capTex = LoadTexture(stem + "_MatCap.png", true, false, mapSize)
                     ?? LoadTexture(stem + "_FoilMatCap.png", true, false, mapSize);
        if (maskTex == null || capTex == null) return;
        material.SetFloat("_UseMatCap", 1);
        material.SetTexture("_MatCapTex", capTex);
        material.SetTexture("_MatCapBlendMask", maskTex);
        material.SetFloat("_MatCapBlendMode", 0);
        material.SetFloat("_MatCapBlend", _preset.matCapBlend);
        material.SetFloat("_MatCapMainStrength", 0.12f);
        material.SetFloat("_MatCapShadowMask", 0.25f);
    }

    private static System.Reflection.MethodInfo SetupOutfitMethod() =>
        Type.GetType("nadena.dev.modular_avatar.core.editor.SetupOutfit, nadena.dev.modular-avatar.core.editor", true)
            .GetMethod("SetupOutfitUI");

    private static void Synchronize(SkinnedMeshRenderer[] cloths, SkinnedMeshRenderer body, string[] keys, string prefix)
    {
        if (keys.Length == 0) return;
        var matched = new HashSet<string>();
        foreach (var cloth in cloths)
        {
            var bindings = new List<BlendshapeBinding>();
            foreach (var key in keys)
            {
                var idx = FindClothKeyIndex(cloth, key, prefix);
                if (idx < 0) continue;
                var localName = cloth.sharedMesh.GetBlendShapeName(idx);
                var reference = new AvatarObjectReference();
                reference.Set(body.gameObject);
                bindings.Add(new BlendshapeBinding
                    { ReferenceMesh = reference, Blendshape = key, LocalBlendshape = localName });
                matched.Add(key);
            }
            if (bindings.Count == 0) continue;
            var sync = cloth.gameObject.AddComponent<ModularAvatarBlendshapeSync>();
            sync.Bindings.AddRange(bindings);
            Report("SYNC " + cloth.name + " keys " + string.Join(",", bindings.Select(b => b.LocalBlendshape)));
        }
        foreach (var key in keys)
            if (!matched.Contains(key)) Problem("no outfit part carries Shape Key " + prefix + key + " or " + key);
    }

    private static HashSet<Transform> WeightedBones(SkinnedMeshRenderer[] cloths)
    {
        var result = new HashSet<Transform>();
        foreach (var cloth in cloths)
        {
            var bones = cloth.bones;
            foreach (var w in cloth.sharedMesh.boneWeights)
            {
                if (w.weight0 > 0 && bones[w.boneIndex0] != null) result.Add(bones[w.boneIndex0]);
                if (w.weight1 > 0 && bones[w.boneIndex1] != null) result.Add(bones[w.boneIndex1]);
                if (w.weight2 > 0 && bones[w.boneIndex2] != null) result.Add(bones[w.boneIndex2]);
                if (w.weight3 > 0 && bones[w.boneIndex3] != null) result.Add(bones[w.boneIndex3]);
            }
        }
        return result;
    }

    private static Dictionary<string, bool> CompareBones(GameObject outfit, SkinnedMeshRenderer[] cloths)
    {
        var merge = outfit.GetComponentInChildren<ModularAvatarMergeArmature>();
        if (merge == null) throw new Exception("Outfit requires Merge Armature");
        var target = merge.mergeTarget.Get(merge).transform;
        var targets = target.GetComponentsInChildren<Transform>(true).GroupBy(t => t.name).ToDictionary(g => g.Key, g => g.First());
        var bones = merge.transform.GetComponentsInChildren<Transform>(true).Where(t => t != merge.transform).ToArray();
        var own = new Dictionary<string, bool>();
        var weighted = WeightedBones(cloths);
        foreach (var name in List("ownRoots"))
        {
            var roots = bones.Where(t => t.name == name).ToArray();
            if (roots.Length != 1) { Problem("expected one outfit root " + name); continue; }
            var chain = roots[0].GetComponentsInChildren<Transform>(true);
            if (!chain.Any(weighted.Contains)) Problem("no garment weights under " + name);
            foreach (var bone in chain)
            {
                if (targets.ContainsKey(bone.name) || bones.Count(t => t.name == bone.name) != 1 || own.ContainsKey(bone.name))
                    Problem("ambiguous garment bone " + bone.name);
                else own.Add(bone.name, weighted.Contains(bone));
            }
        }
        float distance = 0, angle = 0;
        foreach (var bone in bones)
        {
            if (own.ContainsKey(bone.name)) continue;
            if (!targets.TryGetValue(bone.name, out var original))
            {
                Problem("no avatar bone named " + bone.name);
                continue;
            }
            distance = Mathf.Max(distance, Vector3.Distance(bone.position, original.position));
            angle = Mathf.Max(angle, Quaternion.Angle(bone.rotation, original.rotation));
        }
        Report("BONES max distance mm " + (distance * 1000).ToString("F3") + " max angle " + angle.ToString("F2")
               + " scale outfit " + merge.transform.lossyScale + " avatar " + target.lossyScale);
        if (distance > PositionTolerance) Problem("outfit bones are displaced");
        if (angle > AngleTolerance) Report("NOTE bone rotations differ; skinning is still checked by the renders");
        return own;
    }

    private static string BoneName(Transform bone)
    {
        var i = bone.name.LastIndexOf('$');
        return i >= 0 && Guid.TryParse(bone.name.Substring(i + 1), out _) ? bone.name.Substring(0, i) : bone.name;
    }

    private static void CheckAnimatorAndParameters(GameObject avatar, SkinnedMeshRenderer[] cloths, SkinnedMeshRenderer body)
    {
        var descriptor = avatar.GetComponent<VRCAvatarDescriptor>();
        if (descriptor == null)
        {
            Report("NOTE no VRCAvatarDescriptor; skipping Animator/EX Parameter audit");
            return;
        }
        // 1. Audit EX Parameters bit budget (VRChat limit: 256 synced bits).
        if (descriptor.expressionParameters != null && descriptor.expressionParameters.parameters != null)
        {
            int bits = 0;
            var names = new HashSet<string>();
            foreach (var p in descriptor.expressionParameters.parameters)
            {
                if (string.IsNullOrEmpty(p.name)) continue;
                if (!names.Add(p.name)) Problem("duplicate EX parameter name: " + p.name);
                if (!p.networkSynced) continue;
                bits += p.valueType == VRCExpressionParameters.ValueType.Bool ? 1 : 8;
            }
            Report("EX_PARAMS count " + names.Count + " synced_bits " + bits + "/" + MaxExParameterBits);
            if (bits > MaxExParameterBits) Problem("EX parameter bit budget exceeded: " + bits + " > " + MaxExParameterBits);
        }

        // 2. Audit Write Defaults consistency and multi-layer property conflicts across playable layers.
        var bodyPath = AnimationUtility.CalculateTransformPath(body.transform, avatar.transform);
        var clothPaths = new HashSet<string>(cloths.Select(c => AnimationUtility.CalculateTransformPath(c.transform, avatar.transform)));

        foreach (var layerDef in descriptor.baseAnimationLayers)
        {
            var ctrl = layerDef.animatorController as AnimatorController;
            if (ctrl == null) continue;
            int wdOn = 0, wdOff = 0;
            var propWriters = new Dictionary<string, HashSet<string>>();
            foreach (var layer in ctrl.layers)
            {
                var clips = new HashSet<AnimationClip>();
                void WalkStateMachine(AnimatorStateMachine sm)
                {
                    if (sm == null) return;
                    foreach (var child in sm.states)
                    {
                        if (child.state.writeDefaultValues) wdOn++;
                        else wdOff++;
                        CollectClips(child.state.motion, clips);
                    }
                    foreach (var sub in sm.stateMachines) WalkStateMachine(sub.stateMachine);
                }
                WalkStateMachine(layer.stateMachine);
                foreach (var clip in clips)
                {
                    foreach (var b in AnimationUtility.GetCurveBindings(clip))
                    {
                        var relevant = b.path == bodyPath || clothPaths.Contains(b.path);
                        if (!relevant) continue;
                        var key = b.path + ":" + b.propertyName;
                        if (!propWriters.TryGetValue(key, out var writers))
                            propWriters[key] = writers = new HashSet<string>();
                        writers.Add(layer.name);
                    }
                }
            }
            Report("ANIMATOR " + layerDef.type + " wd_on=" + wdOn + " wd_off=" + wdOff);
            if (wdOn > 0 && wdOff > 0)
                Report("NOTE mixed Write Defaults in " + layerDef.type + " (" + wdOn + " ON / " + wdOff + " OFF); verify no BlendShape lockup");
            foreach (var kv in propWriters.Where(kv => kv.Value.Count > 1))
                Report("NOTE multi-layer animation conflict on " + kv.Key + " across layers [" + string.Join(", ", kv.Value) + "]");
        }
    }

    private static void CollectClips(Motion motion, HashSet<AnimationClip> target)
    {
        if (motion is AnimationClip clip) { target.Add(clip); return; }
        if (motion is BlendTree tree)
            foreach (var child in tree.children) CollectClips(child.motion, target);
    }

    private static void CheckConstraints(GameObject avatar, string targetPlatform)
    {
        var unityConstraints = avatar.GetComponentsInChildren<Behaviour>(true).OfType<IConstraint>().ToArray();
        if (targetPlatform == "MOBILE" && unityConstraints.Length > 0)
            Problem("Unity standard Constraints (" + unityConstraints.Length + ") are stripped on Mobile; use VRCConstraint");

        // Build transform dependency graph from parenting + Unity IConstraint + VRCConstraint sources.
        var deps = new Dictionary<Transform, HashSet<Transform>>();
        void AddDep(Transform child, Transform source)
        {
            if (child == null || source == null || child == source) return;
            if (!deps.TryGetValue(child, out var set)) deps[child] = set = new HashSet<Transform>();
            set.Add(source);
        }

        foreach (var tf in avatar.GetComponentsInChildren<Transform>(true))
            if (tf.parent != null && tf != avatar.transform) AddDep(tf, tf.parent);

        int vrcConstraintCount = 0;
        foreach (var c in unityConstraints)
        {
            var comp = c as Component;
            if (comp == null) continue;
            var sources = new List<ConstraintSource>();
            c.GetSources(sources);
            foreach (var s in sources)
            {
                if (s.sourceTransform == null) Problem("null Unity Constraint source on " + comp.name);
                else if (!s.sourceTransform.IsChildOf(avatar.transform)) Problem("external Unity Constraint source on " + comp.name);
                else AddDep(comp.transform, s.sourceTransform);
            }
        }
        foreach (var comp in avatar.GetComponentsInChildren<VRCConstraintBase>(true))
        {
            vrcConstraintCount++;
            foreach (var s in comp.Sources)
            {
                if (s.SourceTransform == null) Problem("null VRCConstraint source on " + comp.name);
                else if (!s.SourceTransform.IsChildOf(avatar.transform)) Problem("external VRCConstraint source on " + comp.name);
                else AddDep(comp.transform, s.SourceTransform);
            }
        }

        var state = new Dictionary<Transform, int>();
        int cycles = 0;
        bool Dfs(Transform node)
        {
            state[node] = 1;
            if (deps.TryGetValue(node, out var nexts))
            {
                foreach (var n in nexts)
                {
                    var st = state.TryGetValue(n, out var v) ? v : 0;
                    if (st == 1) { cycles++; return true; }
                    if (st == 0 && Dfs(n)) return true;
                }
            }
            state[node] = 2;
            return false;
        }
        foreach (var node in deps.Keys)
            if (!state.ContainsKey(node)) Dfs(node);

        Report("CONSTRAINTS unity=" + unityConstraints.Length + " vrc=" + vrcConstraintCount + " cycles=" + cycles);
        if (cycles > 0) Problem("constraint/parent dependency cycle detected (" + cycles + ")");
    }

    private static void CheckOwnBones(GameObject avatar, SkinnedMeshRenderer[] cloths, Dictionary<string, bool> own,
                                      bool play, string targetPlatform)
    {
        var built = avatar.GetComponentsInChildren<Transform>(true).ToLookup(BoneName);
        var weighted = WeightedBones(cloths);
        var physics = avatar.GetComponentsInChildren<VRCPhysBone>(true);
        var roots = List("ownRoots");
        foreach (var expected in own)
        {
            var matches = built[expected.Key].ToArray();
            if (matches.Length != 1) { Problem("missing or ambiguous built bone " + expected.Key); continue; }
            var bone = matches[0];
            if (expected.Value && !weighted.Contains(bone)) Problem("lost weights on " + expected.Key);
            if (!play || !roots.Contains(expected.Key)) continue;
            var components = physics.Where(p => (p.rootTransform != null ? p.rootTransform : p.transform) == bone).ToArray();
            if (components.Length != 1 || !components[0].isActiveAndEnabled)
            {
                Problem("expected one enabled PhysBone at " + expected.Key);
                continue;
            }
            var pb = components[0];
            if (pb.endpointPosition == Vector3.zero &&
                bone.GetComponentsInChildren<Transform>(true).Any(t => t.childCount == 0 && weighted.Contains(t)))
                Problem("weighted leaf needs Endpoint Position or a tip bone under " + expected.Key);
            if (pb.colliders.Any(c => c == null || !c.isActiveAndEnabled || !c.transform.IsChildOf(avatar.transform)))
                Problem("missing, inactive or external collider at " + expected.Key);
            Report("PHYSBONE " + expected.Key + " endpoint " + pb.endpointPosition + " colliders " + pb.colliders.Count);
        }

        // Report avatar-wide PhysBone component & affected-transform totals against VRChat limits.
        var activePb = physics.Where(p => p.isActiveAndEnabled).ToArray();
        var affected = activePb.Sum(p =>
        {
            var r = p.rootTransform != null ? p.rootTransform : p.transform;
            return r.GetComponentsInChildren<Transform>(true).Length;
        });
        var pbLimit = targetPlatform == "MOBILE" ? 8 : 32;
        Report("PHYSBONE_TOTALS components=" + activePb.Length + "/" + pbLimit + " affected_transforms=" + affected);
        if (activePb.Length > pbLimit)
            Problem("PhysBone component count exceeds " + targetPlatform + " Poor limit: " + activePb.Length + " > " + pbLimit);
        Report("BUILT garment-only transforms " + own.Count);
    }

    private static void CheckBuilt(GameObject avatar, SkinnedMeshRenderer[] cloths, SkinnedMeshRenderer body, string targetPlatform)
    {
        var bodyBones = new HashSet<Transform>(body.bones.Where(bone => bone != null));
        var descriptor = avatar.GetComponent<VRCAvatarDescriptor>();
        var clips = descriptor != null
            ? descriptor.baseAnimationLayers.Select(layer => layer.animatorController as AnimatorController)
                .Where(controller => controller != null).SelectMany(controller => controller.animationClips).Distinct().ToArray()
            : Array.Empty<AnimationClip>();
        var totalTriangles = 0;
        var uniqueMaterials = new HashSet<Material>();
        var anchors = new HashSet<Transform>();

        foreach (var cloth in cloths)
        {
            if (cloth.bones.Any(bone => bone == null)) Problem("the built garment " + cloth.name + " has missing bones");
            var tris = cloth.sharedMesh.triangles.Length / 3;
            totalTriangles += tris;
            foreach (var mat in cloth.sharedMaterials)
                if (mat != null)
                {
                    uniqueMaterials.Add(mat);
                    if (targetPlatform == "MOBILE" && mat.shader != null && !mat.shader.name.StartsWith("VRChat/Mobile/"))
                        Problem("non-Mobile shader on " + cloth.name + ": " + mat.shader.name);
                }
            anchors.Add(cloth.probeAnchor);
            var path = AnimationUtility.CalculateTransformPath(cloth.transform, avatar.transform);
            var animated = clips.SelectMany(clip => AnimationUtility.GetCurveBindings(clip))
                .Where(binding => binding.path == path).Select(binding => binding.propertyName).Distinct().ToArray();
            Report("BUILT_PART " + cloth.name + " triangles " + tris + " bounds " + cloth.bounds.size
                   + " anchor " + (cloth.probeAnchor != null ? cloth.probeAnchor.name : "none")
                   + " animated [" + string.Join(", ", animated) + "]");
        }
        var used = WeightedBones(cloths).ToArray();
        var separate = used.Where(bone => !bodyBones.Contains(bone)).Select(bone => bone.name).ToArray();
        Report("BUILT parts " + cloths.Length + " total_triangles " + totalTriangles
               + " unique_materials " + uniqueMaterials.Count + " bones_in_use " + used.Length
               + " not shared with the body: " + string.Join(", ", separate));
        if (cloths.Length > 1 && (anchors.Contains(null) || anchors.Count > 1))
            Report("NOTE multiple SkinnedMeshRenderers lack a unified Probe Anchor; set MA Mesh Settings on the Prefab");
    }

    private static Bounds CombinedBounds(SkinnedMeshRenderer[] cloths)
    {
        var bounds = cloths[0].bounds;
        for (var i = 1; i < cloths.Length; i++) bounds.Encapsulate(cloths[i].bounds);
        return bounds;
    }

    private const string PlayKey = "OutfitCheck.PlayCloths";

    [InitializeOnLoadMethod]
    private static void RegisterPlayCheck() => EditorApplication.playModeStateChanged += state =>
    {
        var raw = SessionState.GetString(PlayKey, "");
        if (raw.Length == 0 || state != PlayModeStateChange.EnteredPlayMode) return;
        SessionState.EraseString(PlayKey);
        try
        {
            var names = new HashSet<string>(raw.Split(',').Where(v => v.Length > 0));
            var descriptor = Object.FindObjectsOfType<VRCAvatarDescriptor>().SingleOrDefault(d => d.isActiveAndEnabled);
            var avatar = descriptor != null ? descriptor.gameObject : GameObject.Find("Avatar");
            if (avatar == null) throw new Exception("Avatar root not found in Play Mode");
            var cloths = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).Where(r => names.Contains(r.name)).ToArray();
            if (cloths.Length == 0) throw new Exception("No built outfit SkinnedMeshRenderers found in Play Mode");
            Time.captureFramerate = 60;
            Report("PLAY manager " + (PhysBoneManager.Inst != null) + " parts " + cloths.Length);
            if (PhysBoneManager.Inst == null) throw new Exception("PhysBone manager unavailable");
            Render(avatar, cloths, null, Argument("outDir"), true);
        }
        catch (Exception ex) { Problem(ex.ToString()); Finish(); }
    };

    private static void Render(GameObject avatar, SkinnedMeshRenderer[] cloths, SkinnedMeshRenderer body,
                               string outDir, bool play = false)
    {
        var animator = avatar.GetComponent<Animator>();
        var bones = animator != null && animator.isHuman
            ? Enum.GetValues(typeof(HumanBodyBones)).Cast<HumanBodyBones>().Where(b => b != HumanBodyBones.LastBone)
                .Select(b => (b, t: animator.GetBoneTransform(b))).Where(p => p.t != null).ToDictionary(p => p.b, p => p.t)
            : new Dictionary<HumanBodyBones, Transform>();
        var rest = bones.ToDictionary(p => p.Key, p => p.Value.localRotation);
        foreach (var renderer in avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true))
        {
            renderer.forceMatrixRecalculationPerRender = true;
            renderer.updateWhenOffscreen = true;
        }
        var light = new GameObject("Light").AddComponent<Light>();
        light.type = LightType.Directional;
        light.transform.rotation = Quaternion.Euler(35, 160, 0);
        RenderSettings.ambientMode = UnityEngine.Rendering.AmbientMode.Flat;
        RenderSettings.ambientLight = Color.gray;

        // Compute dynamic framing from garment bounds so tall, chibi, skirt, or shoe outfits never clip out of frame.
        var bounds = CombinedBounds(cloths);
        var center = bounds.center;
        var span = Mathf.Max(bounds.size.x, bounds.size.y, bounds.size.z, 0.25f);
        var fullView = FloatArgument("fullView", 0f);
        if (fullView <= 0f) fullView = span * 0.72f;
        var closeView = FloatArgument("closeView", 0f);
        if (closeView <= 0f) closeView = Mathf.Max(span * 0.30f, 0.14f);
        var closeLift = bounds.size.y * 0.16f;

        var camera = new GameObject("Camera").AddComponent<Camera>();
        camera.enabled = false;
        camera.orthographic = true;
        camera.orthographicSize = fullView;
        camera.nearClipPlane = 0.01f;
        camera.clearFlags = CameraClearFlags.SolidColor;
        camera.backgroundColor = new Color(0.8f, 0.8f, 0.8f);

        var aPoseDeg = Argument("restPose", "T").Equals("A", StringComparison.OrdinalIgnoreCase)
            ? FloatArgument("aPoseAngle", 35f) : 0f;

        float amount = 1;
        void Turn(HumanBodyBones bone, Vector3 axis, float degrees)
        {
            if (bones.TryGetValue(bone, out var t)) t.rotation = Quaternion.AngleAxis(degrees * amount, axis) * t.rotation;
        }
        void Pair(HumanBodyBones left, HumanBodyBones right, Vector3 axis, float degrees, float mirror)
        {
            Turn(left, axis, degrees);
            Turn(right, axis, degrees * mirror);
        }
        void Arms(Vector3 axis, float shoulder, float arm)
        {
            var adjArm = axis == Vector3.forward ? arm - aPoseDeg : arm;
            Pair(HumanBodyBones.LeftShoulder, HumanBodyBones.RightShoulder, axis, shoulder, -1);
            Pair(HumanBodyBones.LeftUpperArm, HumanBodyBones.RightUpperArm, axis, adjArm, -1);
        }
        var poses = new Dictionary<string, Action>
        {
            ["rest"] = () => { },
            ["arms_down"] = () => Arms(Vector3.forward, 8, 62),
            ["arms_up"] = () => Arms(Vector3.forward, -20, -50),
            ["arms_forward"] = () => Arms(Vector3.up, 12, 70),
            ["elbows_bent"] = () =>
            {
                Arms(Vector3.forward, 8, 65);
                Pair(HumanBodyBones.LeftLowerArm, HumanBodyBones.RightLowerArm, Vector3.right, -115, 1);
            },
            ["squat"] = () =>
            {
                Pair(HumanBodyBones.LeftUpperLeg, HumanBodyBones.RightUpperLeg, Vector3.right, -95, 1);
                Pair(HumanBodyBones.LeftLowerLeg, HumanBodyBones.RightLowerLeg, Vector3.right, 110, 1);
                Turn(HumanBodyBones.Spine, Vector3.right, 20);
                Arms(Vector3.forward, 0, 50);
            },
            ["sit"] = () =>
            {
                Pair(HumanBodyBones.LeftUpperLeg, HumanBodyBones.RightUpperLeg, Vector3.right, -95, 1);
                Pair(HumanBodyBones.LeftLowerLeg, HumanBodyBones.RightLowerLeg, Vector3.right, 95, 1);
                Turn(HumanBodyBones.Spine, Vector3.right, 10);
                Arms(Vector3.forward, 6, 58);
                Pair(HumanBodyBones.LeftLowerArm, HumanBodyBones.RightLowerArm, Vector3.right, -75, 1);
            },
            ["twist"] = () =>
            {
                Turn(HumanBodyBones.Spine, Vector3.up, 20);
                Turn(HumanBodyBones.Chest, Vector3.up, 20);
                Arms(Vector3.forward, 0, 50);
            },
        };

        void Shoot(string label, float degrees)
        {
            var direction = Quaternion.AngleAxis(degrees, Vector3.up) * Vector3.forward;
            camera.transform.position = center + direction * 3;
            camera.transform.LookAt(center);
            var target = new RenderTexture(ImageSize, ImageSize, 24) { antiAliasing = 4 };
            camera.targetTexture = target;
            camera.Render();
            RenderTexture.active = target;
            var image = new Texture2D(ImageSize, ImageSize, TextureFormat.RGB24, false);
            image.ReadPixels(new Rect(0, 0, ImageSize, ImageSize), 0, 0);
            File.WriteAllBytes(Path.Combine(outDir, (play ? "play_" : "unity_") + label + ".png"), image.EncodeToPNG());
            RenderTexture.active = null;
            camera.targetTexture = null;
            target.Release();
            Object.DestroyImmediate(target);
            Object.DestroyImmediate(image);
        }

        if (play)
        {
            poses["walk"] = () =>
            {
                Turn(HumanBodyBones.LeftUpperLeg, Vector3.right, -35);
                Turn(HumanBodyBones.RightUpperLeg, Vector3.right, 25);
                Turn(HumanBodyBones.LeftLowerLeg, Vector3.right, 15);
                Turn(HumanBodyBones.RightLowerLeg, Vector3.right, 30);
                Arms(Vector3.forward, 6, 56);
            };
            poses["spin"] = () => Arms(Vector3.forward, 5, 45);
            var sequence = poses.ToArray();
            if (bones.TryGetValue(HumanBodyBones.Head, out var headBone))
            {
                var height = headBone.position.y;
                center = new Vector3(bounds.center.x, Mathf.Lerp(bounds.center.y, height * 0.55f, 0.5f), bounds.center.z);
                camera.orthographicSize = Mathf.Max(fullView, height * 0.65f);
            }
            var pbBones = avatar.GetComponentsInChildren<VRCPhysBone>(true)
                .Where(p => p.isActiveAndEnabled)
                .SelectMany(p => (p.rootTransform != null ? p.rootTransform : p.transform).GetComponentsInChildren<Transform>(true))
                .Distinct().ToArray();
            var prevRot = new Dictionary<Transform, Quaternion>();
            float maxTailDelta = 0f;

            int index = 0, frame = 0, last = -1;
            const int settleFrames = 110;
            // Guard against third-party editor toolbar callbacks that dereference missing windows in batch mode.
            if (Application.isBatchMode && EditorApplication.update != null)
                foreach (var callback in EditorApplication.update.GetInvocationList())
                    if (callback.Method.DeclaringType?.FullName == "jp.lilxyzw.editortoolbox.ToolbarExtension"
                        && callback.Method.Name == "GetVisualElements")
                    {
                        Report("PLAY skipping window-only toolbar callback in batch mode");
                        EditorApplication.update -= (EditorApplication.CallbackFunction)callback;
                    }
            EditorApplication.update += Step;
            void Step()
            {
                if (last == Time.frameCount) return;
                last = Time.frameCount;
                try
                {
                    var pose = sequence[index];
                    // Track angular velocity over the last 20 frames (excluding continuous spin) to detect PhysBone jitter.
                    if (pose.Key != "spin" && frame >= settleFrames - 20 && frame < settleFrames)
                    {
                        foreach (var b in pbBones)
                        {
                            if (prevRot.TryGetValue(b, out var oldR))
                                maxTailDelta = Mathf.Max(maxTailDelta, Quaternion.Angle(oldR, b.localRotation));
                            prevRot[b] = b.localRotation;
                        }
                    }
                    if (frame == settleFrames)
                    {
                        if (pose.Key != "spin" && pbBones.Length > 0)
                        {
                            Report("PLAY_SETTLE " + pose.Key + " max_tail_deg_per_frame=" + maxTailDelta.ToString("F2"));
                            if (maxTailDelta > OscillationDegThreshold)
                                Report("NOTE possible PhysBone oscillation/jitter in " + pose.Key + " (" + maxTailDelta.ToString("F2") + " deg/frame)");
                        }
                        prevRot.Clear();
                        maxTailDelta = 0f;
                        Shoot(pose.Key + "_front", 25);
                        Shoot(pose.Key + "_back", 180);
                        Shoot(pose.Key + "_side", 90);
                        frame = 0;
                        if (++index == sequence.Length)
                        {
                            EditorApplication.update -= Step;
                            Report("PLAY done");
                            Finish();
                            return;
                        }
                        pose = sequence[index];
                    }
                    foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
                    avatar.transform.rotation = Quaternion.identity;
                    amount = Mathf.Clamp01(frame / 30f);
                    pose.Value();
                    if (pose.Key == "spin")
                        avatar.transform.rotation = Quaternion.AngleAxis((frame + 1 - settleFrames) * 6f, Vector3.up);
                    frame++;
                }
                catch (Exception ex) { EditorApplication.update -= Step; Problem(ex.ToString()); Finish(); }
            }
            return;
        }

        foreach (var pose in poses)
        {
            foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
            pose.Value();
            Shoot(pose.Key + "_front", 30);
            Shoot(pose.Key + "_back", 180);
            if (pose.Key == "elbows_bent" || pose.Key == "sit") Shoot(pose.Key + "_side", 90);
        }
        foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
        poses["arms_down"]();
        Shoot("arms_down_side", 90);
        camera.orthographicSize = closeView;
        center += Vector3.up * closeLift;
        Shoot("close_front", 15);
        Shoot("close_quarter", -40);
        Shoot("close_back", 180);
        center -= Vector3.up * closeLift;
        camera.orthographicSize = fullView;

        var prefix = Argument("keyPrefix");
        foreach (var key in List("keys"))
        {
            var bodyIndex = body.sharedMesh.GetBlendShapeIndex(key);
            var bodyRest = bodyIndex < 0 ? 0 : body.GetBlendShapeWeight(bodyIndex);
            var saved = new List<(SkinnedMeshRenderer cloth, int index, float rest)>();
            SetKey(body, key, 100);
            foreach (var cloth in cloths)
            {
                var idx = FindClothKeyIndex(cloth, key, prefix);
                if (idx < 0) continue;
                saved.Add((cloth, idx, cloth.GetBlendShapeWeight(idx)));
                cloth.SetBlendShapeWeight(idx, 100);
            }
            Shoot(key + "_front", 30);
            Shoot(key + "_side", 90);
            if (bodyIndex >= 0) body.SetBlendShapeWeight(bodyIndex, bodyRest);
            foreach (var item in saved) item.cloth.SetBlendShapeWeight(item.index, item.rest);
        }

        var hideList = List("hideParts");
        if (Argument("toggleCheck") == "1" || hideList.Length > 0)
        {
            foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
            poses["arms_down"]();
            var targets = hideList.Length > 0
                ? cloths.Where(c => hideList.Contains(c.name)).ToArray()
                : (cloths.Length > 1 ? cloths : Array.Empty<SkinnedMeshRenderer>());
            foreach (var part in targets)
            {
                var wasActive = part.gameObject.activeSelf;
                part.gameObject.SetActive(false);
                Shoot("without_" + part.name + "_front", 25);
                Shoot("without_" + part.name + "_back", 180);
                part.gameObject.SetActive(wasActive);
            }
        }

        foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
        Object.DestroyImmediate(camera.gameObject);
        Object.DestroyImmediate(light.gameObject);
    }
}
