// Dresses an avatar with Modular Avatar, builds a processed copy, checks it and renders poses.
// Copy into Assets/Editor of a disposable copy of the avatar's project, then run:
//   Unity.exe -batchmode -quit -projectPath PROJECT -logFile LOG -executeMethod OutfitCheck.Run
//     -avatar Assets/.../Avatar.prefab -outfit Assets/.../Outfit.fbx -extra Assets/.../Shorts.fbx
//     [-texture Assets/.../Color.png]
//     -body Body_base -keys A,B -keyPrefix TShirt_ -hide X_OFF -disable Bra -outDir DIR
//     [-ownRoots CapeRoot,SkirtRoot] [-play 1]
// -ownRoots names unique, disjoint garment-only subtrees under Merge Armature.
// First use the FBX to create the prefab. Add PhysBones and colliders to the prefab, then
// pass that .prefab as -outfit to test the saved setup without recreating materials or sync.
// With -play 1 omit -quit. Each declared root must drive a PhysBone. The processed scene
// stays in the disposable project's Assets folder. Inspect play_*.png even on success.
// Do not pass -nographics: the renders need a GPU. -extra is a preview garment and is not saved.
// With -texture the outfit gets a cel material: tinted shadows, rim light and an outline in the cloth's own hue.
// If that file is X_Color.png, the maps beside it from paint_garment.py --maps are used too, and
// X_FoilMatCap.png, a metal MatCap you supply, is shown where X_Foil.png is white.
// Treat RESULT ok as a batch check. Automatic sync, shape-key captures and mesh checks target the
// first renderer. Captures drive both shape keys directly and Play Mode disables the Animator.
// Check body-driven animation, the saved materials and all renderers using unity-verification.md.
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
using VRC.SDK3.Avatars.Components;
using VRC.SDK3.Dynamics.PhysBone.Components;
using VRC.Dynamics;
using Object = UnityEngine.Object;

public static class OutfitCheck
{
    private const float PositionTolerance = 0.0005f;
    private const float AngleTolerance = 0.5f;
    private const int ImageSize = 1400;
    private const int BothSides = 0;
    private const int TextureSize = 4096;
    private const float FullView = 0.42f;
    private const float CloseView = 0.17f;
    private const float CloseLift = 0.10f;
    private const float KnitTiling = 18;
    private const float KnitStrength = 0.35f;
    private const string ColorSuffix = "_Color.png";
    // Starting values close to common VRChat costumes; tune them next to the avatar's own costume.
    private static readonly Color FirstShadow = new Color(0.72f, 0.62f, 0.84f);
    private static readonly Color SecondShadow = new Color(0.66f, 0.64f, 0.85f);
    private static readonly Color RimLight = new Color(0.70f, 0.67f, 0.90f, 0.35f);
    private static readonly Color OutlineTint = new Color(0.52f, 0.44f, 0.60f);
    // With a painted shadow texture, the first shadow needs no extra tint.
    private static readonly Color DeepShadowOverMap = new Color(0.72f, 0.62f, 0.86f);
    private static readonly Color ShadowEdge = new Color(0.85f, 0.35f, 0.50f);
    private static readonly Color WarmRim = new Color(1.0f, 0.66f, 0.78f, 0.28f);
    private static readonly List<string> Problems = new List<string>();

    private static string Argument(string name, string fallback = "")
    {
        var arguments = Environment.GetCommandLineArgs();
        var index = Array.IndexOf(arguments, "-" + name);
        return index >= 0 && index + 1 < arguments.Length ? arguments[index + 1] : fallback;
    }

    private static string[] List(string name) =>
        Argument(name).Split(',').Where(value => value.Length > 0).ToArray();

    private static void Report(string text) => Debug.Log("OUTFIT " + text);

    private static void Problem(string text)
    {
        Problems.Add(text);
        Report("PROBLEM " + text);
    }

    public static void Run()
    {
        Problems.Clear();
        var play = Argument("play") == "1";
        if (play && Environment.GetCommandLineArgs().Contains("-quit"))
            throw new ArgumentException("Remove -quit so Play Mode can finish");
        var outDir = Argument("outDir");
        Directory.CreateDirectory(outDir);
        EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        var avatar = Object.Instantiate(AssetDatabase.LoadAssetAtPath<GameObject>(Argument("avatar")));
        avatar.name = "Avatar";
        avatar.transform.SetPositionAndRotation(Vector3.zero, Quaternion.identity);
        var body = avatar.transform.Find(Argument("body")).GetComponent<SkinnedMeshRenderer>();
        foreach (var name in List("disable")) avatar.transform.Find(name).gameObject.SetActive(false);
        foreach (var name in List("hide")) SetKey(body, name, 100);

        var outfitPath = Argument("outfit");
        var prefab = outfitPath.EndsWith(".prefab", StringComparison.OrdinalIgnoreCase);
        var outfit = prefab
            ? (GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(outfitPath), avatar.transform)
            : Dress(avatar, outfitPath, new Color(0.25f, 0.42f, 0.72f), Argument("texture"));
        var cloth = outfit.GetComponentInChildren<SkinnedMeshRenderer>();
        if (!prefab)
        {
            Synchronize(cloth, body, List("keys"), Argument("keyPrefix"));
            PrefabUtility.SaveAsPrefabAsset(outfit, Path.ChangeExtension(outfitPath, ".prefab"));
        }
        foreach (var path in List("extra")) Dress(avatar, path, new Color(0.12f, 0.12f, 0.14f));
        var ownBones = CompareBones(outfit, cloth);

        var clothName = cloth.name;
        // The build step refuses prefab instances; a clone has none.
        var source = avatar;
        avatar = Object.Instantiate(source);
        source.SetActive(false);
        AvatarProcessor.ProcessAvatar(avatar);
        var built = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).First(r => r.name == clothName);
        body = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).First(r => r.name == Argument("body"));
        CheckBuilt(avatar, built, body);
        CheckOwnBones(avatar, built, ownBones, play);
        Render(avatar, built, body, outDir);
        if (!play || Problems.Count != 0) { Finish(); return; }

        Object.DestroyImmediate(source);
        avatar.GetComponent<Animator>().enabled = false;
        var scenePath = AssetDatabase.GenerateUniqueAssetPath("Assets/OutfitCheck.unity");
        if (!EditorSceneManager.SaveScene(EditorSceneManager.GetActiveScene(), scenePath))
            throw new IOException("Failed to save " + scenePath);
        SessionState.SetString(PlayKey, clothName);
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

    private static GameObject Dress(GameObject avatar, string path, Color color, string texture = "")
    {
        var importer = (ModelImporter)AssetImporter.GetAtPath(path);
        var configured = importer.isReadable && !importer.importCameras && !importer.importLights && !importer.importAnimation;
        importer.isReadable = true;
        importer.importCameras = importer.importLights = importer.importAnimation = false;
        if (!configured) importer.SaveAndReimport();
        var outfit = (GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(path));
        outfit.transform.SetParent(avatar.transform, false);
        var material = new Material(Shader.Find("lilToon")) { color = color };
        // An open garment shows its inside through the collar and sleeves.
        material.SetInt("_Cull", BothSides);
        // Flat colour hides dents and shape changes.
        material.SetFloat("_UseShadow", 1);
        if (texture.Length > 0) ApplyCelStyle(material, texture);
        AssetDatabase.CreateAsset(material, Path.ChangeExtension(path, ".mat"));
        foreach (var renderer in outfit.GetComponentsInChildren<SkinnedMeshRenderer>())
            renderer.sharedMaterials = renderer.sharedMaterials.Select(_ => material).ToArray();
        SetupOutfitMethod().Invoke(null, new object[] { outfit });
        var merge = outfit.GetComponentInChildren<ModularAvatarMergeArmature>();
        if (merge == null) throw new Exception("Setup Outfit did not add Merge Armature to " + path);
        Report("SETUP " + outfit.name + " target '" + merge.mergeTarget.referencePath + "' prefix '" + merge.prefix
               + "' suffix '" + merge.suffix + "'");
        return outfit;
    }

    private static void ApplyCelStyle(Material material, string path)
    {
        var texture = LoadTexture(path, true);
        material.shader = Shader.Find("Hidden/lilToonOutline");
        material.color = Color.white;
        material.SetTexture("_MainTex", texture);
        material.SetColor("_ShadowColor", FirstShadow);
        material.SetColor("_Shadow2ndColor", SecondShadow);
        material.SetFloat("_ShadowStrength", 0.5f);
        material.SetFloat("_ShadowBorder", 0.45f);
        material.SetFloat("_ShadowBlur", 0.12f);
        material.SetFloat("_Shadow2ndBorder", 0.15f);
        material.SetFloat("_Shadow2ndBlur", 0.2f);
        material.SetFloat("_UseRim", 1);
        material.SetColor("_RimColor", RimLight);
        material.SetFloat("_RimBorder", 0.45f);
        material.SetFloat("_RimBlur", 0.2f);
        material.SetFloat("_RimFresnelPower", 4);
        material.SetFloat("_RimShadowMask", 0.5f);
        material.SetTexture("_OutlineTex", texture);
        material.SetColor("_OutlineColor", OutlineTint);
        material.SetFloat("_OutlineWidth", 0.06f);
        material.SetFloat("_OutlineFixWidth", 0.3f);
        if (path.EndsWith(ColorSuffix)) ApplyMaps(material, path.Substring(0, path.Length - ColorSuffix.Length));
    }

    private static Texture2D LoadTexture(string path, bool isColor, bool isNormal = false)
    {
        var importer = AssetImporter.GetAtPath(path) as TextureImporter;
        if (importer == null) return null;
        importer.textureType = isNormal ? TextureImporterType.NormalMap : TextureImporterType.Default;
        importer.sRGBTexture = isColor;
        importer.maxTextureSize = TextureSize;
        // VRChat rejects avatars whose mipmapped textures do not stream.
        importer.mipmapEnabled = importer.streamingMipmaps = true;
        importer.textureCompression = TextureImporterCompression.CompressedHQ;
        // Large textures compress slowly; this skips files whose content and settings are unchanged.
        AssetDatabase.WriteImportSettingsIfDirty(path);
        AssetDatabase.ImportAsset(path);
        return AssetDatabase.LoadAssetAtPath<Texture2D>(path);
    }

    private static void ApplyMaps(Material material, string stem)
    {
        var normal = LoadTexture(stem + "_Normal.png", false, true);
        if (normal != null)
        {
            material.SetFloat("_UseBumpMap", 1);
            material.SetTexture("_BumpMap", normal);
        }
        var knit = LoadTexture(stem + "_Knit.png", false, true);
        if (knit != null)
        {
            material.SetFloat("_UseBump2ndMap", 1);
            material.SetTexture("_Bump2ndMap", knit);
            material.SetTextureScale("_Bump2ndMap", Vector2.one * KnitTiling);
            material.SetFloat("_Bump2ndScale", KnitStrength);
        }
        var shadow = LoadTexture(stem + "_ShadowColor.png", true);
        if (shadow != null)
        {
            material.SetTexture("_ShadowColorTex", shadow);
            material.SetTexture("_Shadow2ndColorTex", shadow);
            material.SetColor("_ShadowColor", Color.white);
            material.SetColor("_Shadow2ndColor", DeepShadowOverMap);
            material.SetColor("_ShadowBorderColor", ShadowEdge);
            material.SetFloat("_ShadowBorderRange", 0.05f);
            material.SetFloat("_ShadowStrength", 0.9f);
            material.SetColor("_RimColor", WarmRim);
            // A crisp rim draws hard lines along folds in the normal map.
            material.SetFloat("_RimBlur", 0.55f);
            material.SetFloat("_RimNormalStrength", 0.4f);
        }
        var occlusion = LoadTexture(stem + "_AO.png", false);
        if (occlusion != null) material.SetTexture("_ShadowBorderMask", occlusion);
        var foil = LoadTexture(stem + "_Foil.png", false);
        var metal = LoadTexture(stem + "_FoilMatCap.png", true);
        if (foil == null || metal == null) return;
        material.SetFloat("_UseMatCap", 1);
        material.SetTexture("_MatCapTex", metal);
        material.SetTexture("_MatCapBlendMask", foil);
        // Normal blending replaces the printed gold; adding would wash it out to white.
        material.SetFloat("_MatCapBlendMode", 0);
        material.SetFloat("_MatCapBlend", 0.9f);
        material.SetFloat("_MatCapMainStrength", 0.12f);
        material.SetFloat("_MatCapShadowMask", 0.25f);
    }

    // Modular Avatar's editor assembly is not auto-referenced, so scripts in Assets/Editor cannot name it.
    private static System.Reflection.MethodInfo SetupOutfitMethod() =>
        Type.GetType("nadena.dev.modular_avatar.core.editor.SetupOutfit, nadena.dev.modular-avatar.core.editor", true)
            .GetMethod("SetupOutfitUI");

    private static void Synchronize(SkinnedMeshRenderer cloth, SkinnedMeshRenderer body, string[] keys, string prefix)
    {
        if (keys.Length == 0) return;
        var sync = cloth.gameObject.AddComponent<ModularAvatarBlendshapeSync>();
        foreach (var key in keys)
        {
            if (cloth.sharedMesh.GetBlendShapeIndex(prefix + key) < 0) Problem("garment lacks " + prefix + key);
            var reference = new AvatarObjectReference();
            reference.Set(body.gameObject);
            sync.Bindings.Add(new BlendshapeBinding
                { ReferenceMesh = reference, Blendshape = key, LocalBlendshape = prefix + key });
        }
    }

    private static HashSet<Transform> WeightedBones(SkinnedMeshRenderer cloth)
    {
        var bones = cloth.bones;
        return cloth.sharedMesh.boneWeights.SelectMany(w => new[]
            { (w.boneIndex0, w.weight0), (w.boneIndex1, w.weight1), (w.boneIndex2, w.weight2), (w.boneIndex3, w.weight3) })
            .Where(pair => pair.Item2 > 0).Select(pair => bones[pair.Item1]).Where(t => t != null).ToHashSet();
    }

    private static Dictionary<string, bool> CompareBones(GameObject outfit, SkinnedMeshRenderer cloth)
    {
        var merge = outfit.GetComponentInChildren<ModularAvatarMergeArmature>();
        if (merge == null) throw new Exception("Outfit requires Merge Armature");
        var target = merge.mergeTarget.Get(merge).transform;
        var targets = target.GetComponentsInChildren<Transform>(true).GroupBy(t => t.name).ToDictionary(g => g.Key, g => g.First());
        var bones = merge.transform.GetComponentsInChildren<Transform>(true).Where(t => t != merge.transform).ToArray();
        var own = new Dictionary<string, bool>();
        var weighted = WeightedBones(cloth);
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

    // Merge Armature can append a GUID to the root of a retained subtree.
    private static string BoneName(Transform bone)
    {
        var i = bone.name.LastIndexOf('$');
        return i >= 0 && Guid.TryParse(bone.name.Substring(i + 1), out _) ? bone.name.Substring(0, i) : bone.name;
    }

    private static void CheckOwnBones(GameObject avatar, SkinnedMeshRenderer cloth, Dictionary<string, bool> own, bool play)
    {
        var built = avatar.GetComponentsInChildren<Transform>(true).ToLookup(BoneName);
        var weighted = WeightedBones(cloth);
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
        Report("BUILT garment-only transforms " + own.Count);
    }

    private static void CheckBuilt(GameObject avatar, SkinnedMeshRenderer cloth, SkinnedMeshRenderer body)
    {
        if (cloth.bones.Any(bone => bone == null)) Problem("the built garment has missing bones");
        var bodyBones = new HashSet<Transform>(body.bones.Where(bone => bone != null));
        var used = WeightedBones(cloth).ToArray();
        var separate = used.Where(bone => !bodyBones.Contains(bone)).Select(bone => bone.name).ToArray();
        Report("BUILT bones in use " + used.Length + " not shared with the body: " + string.Join(", ", separate));
        Report("BUILT triangles " + cloth.sharedMesh.triangles.Length / 3 + " bounds " + cloth.bounds.size);

        var path = AnimationUtility.CalculateTransformPath(cloth.transform, avatar.transform);
        var descriptor = avatar.GetComponent<VRCAvatarDescriptor>();
        var animated = descriptor.baseAnimationLayers.Select(layer => layer.animatorController as AnimatorController)
            .Where(controller => controller != null).SelectMany(controller => controller.animationClips).Distinct()
            .SelectMany(clip => AnimationUtility.GetCurveBindings(clip)).Where(binding => binding.path == path)
            .Select(binding => binding.propertyName).Distinct().ToArray();
        Report("BUILT animated garment properties: " + string.Join(", ", animated));
    }

    private const string PlayKey = "OutfitCheck.PlayCloth";

    // Register on each script load so projects with or without Domain Reload use the same callback.
    [InitializeOnLoadMethod]
    private static void RegisterPlayCheck() => EditorApplication.playModeStateChanged += state =>
    {
        var name = SessionState.GetString(PlayKey, "");
        if (name.Length == 0 || state != PlayModeStateChange.EnteredPlayMode) return;
        SessionState.EraseString(PlayKey);
        try
        {
            var avatar = Object.FindObjectsOfType<VRCAvatarDescriptor>().Single(d => d.isActiveAndEnabled).gameObject;
            var cloth = avatar.GetComponentsInChildren<SkinnedMeshRenderer>().Single(r => r.name == name);
            Time.captureFramerate = 60;
            Report("PLAY manager " + (PhysBoneManager.Inst != null));
            if (PhysBoneManager.Inst == null) throw new Exception("PhysBone manager unavailable");
            Render(avatar, cloth, null, Argument("outDir"), true);
        }
        catch (Exception ex) { Problem(ex.ToString()); Finish(); }
    };

    private static void Render(GameObject avatar, SkinnedMeshRenderer cloth, SkinnedMeshRenderer body, string outDir, bool play = false)
    {
        var animator = avatar.GetComponent<Animator>();
        var bones = Enum.GetValues(typeof(HumanBodyBones)).Cast<HumanBodyBones>().Where(b => b != HumanBodyBones.LastBone)
            .Select(b => (b, t: animator.GetBoneTransform(b))).Where(p => p.t != null).ToDictionary(p => p.b, p => p.t);
        var rest = bones.ToDictionary(p => p.Key, p => p.Value.localRotation);
        foreach (var renderer in avatar.GetComponentsInChildren<SkinnedMeshRenderer>())
        {
            renderer.forceMatrixRecalculationPerRender = true;
            renderer.updateWhenOffscreen = true;
        }
        var light = new GameObject("Light").AddComponent<Light>();
        light.type = LightType.Directional;
        light.transform.rotation = Quaternion.Euler(35, 160, 0);
        RenderSettings.ambientMode = UnityEngine.Rendering.AmbientMode.Flat;
        RenderSettings.ambientLight = Color.gray;
        var camera = new GameObject("Camera").AddComponent<Camera>();
        camera.enabled = false;
        camera.orthographic = true;
        camera.orthographicSize = FullView;
        camera.nearClipPlane = 0.01f;
        camera.clearFlags = CameraClearFlags.SolidColor;
        camera.backgroundColor = new Color(0.8f, 0.8f, 0.8f);
        var center = cloth.bounds.center;

        // (bone, world axis, degrees); the avatar stands in T-pose facing +Z, its left arm along -X.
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
            Pair(HumanBodyBones.LeftShoulder, HumanBodyBones.RightShoulder, axis, shoulder, -1);
            Pair(HumanBodyBones.LeftUpperArm, HumanBodyBones.RightUpperArm, axis, arm, -1);
        }
        var poses = new Dictionary<string, Action>
        {
            ["rest"] = () => { },
            ["arms_down"] = () => Arms(Vector3.forward, 8, 62),
            ["arms_up"] = () => Arms(Vector3.forward, -20, -50),
            ["arms_forward"] = () => Arms(Vector3.up, 12, 70),
            ["squat"] = () =>
            {
                Pair(HumanBodyBones.LeftUpperLeg, HumanBodyBones.RightUpperLeg, Vector3.right, -95, 1);
                Pair(HumanBodyBones.LeftLowerLeg, HumanBodyBones.RightLowerLeg, Vector3.right, 110, 1);
                Turn(HumanBodyBones.Spine, Vector3.right, 20);
                Arms(Vector3.forward, 0, 50);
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
            var height = bones[HumanBodyBones.Head].position.y;
            // Leave room above the head for raised sleeves and below the hips for long hems.
            center = Vector3.up * height * 0.70f;
            camera.orthographicSize = height * 0.82f;
            int index = 0, frame = 0, last = -1;
            const int settleFrames = 110;
            // This optional toolbar extension dereferences a missing window in batch mode,
            // aborting the entire update list before the capture callback can run.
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
                    if (frame == settleFrames)
                    {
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
                    // Capture during the turn so inertia is visible even after the arms settle.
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
        }
        foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
        poses["arms_down"]();
        Shoot("arms_down_side", 90);
        camera.orthographicSize = CloseView;
        center += Vector3.up * CloseLift;
        Shoot("close_front", 15);
        Shoot("close_quarter", -40);
        Shoot("close_back", 180);
        center -= Vector3.up * CloseLift;
        camera.orthographicSize = FullView;
        foreach (var key in List("keys"))
        {
            var bodyIndex = body.sharedMesh.GetBlendShapeIndex(key);
            var clothIndex = cloth.sharedMesh.GetBlendShapeIndex(Argument("keyPrefix") + key);
            var bodyRest = bodyIndex < 0 ? 0 : body.GetBlendShapeWeight(bodyIndex);
            var clothRest = clothIndex < 0 ? 0 : cloth.GetBlendShapeWeight(clothIndex);
            SetKey(body, key, 100);
            SetKey(cloth, Argument("keyPrefix") + key, 100);
            Shoot(key + "_front", 30);
            Shoot(key + "_side", 90);
            SetKey(body, key, bodyRest);
            SetKey(cloth, Argument("keyPrefix") + key, clothRest);
        }
        // The saved scene must start in the original pose to avoid applying angles twice.
        foreach (var bone in rest) bones[bone.Key].localRotation = bone.Value;
        Object.DestroyImmediate(camera.gameObject);
        Object.DestroyImmediate(light.gameObject);
    }
}
