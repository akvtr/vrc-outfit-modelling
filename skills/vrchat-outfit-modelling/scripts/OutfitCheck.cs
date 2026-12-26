// Dresses an avatar with Modular Avatar, builds a processed copy, checks it and renders poses.
// Copy into Assets/Editor of a disposable copy of the avatar's project, then run:
//   Unity.exe -batchmode -quit -projectPath PROJECT -logFile LOG -executeMethod OutfitCheck.Run
//     -avatar Assets/.../Avatar.prefab -outfit Assets/.../Outfit.fbx -extra Assets/.../Shorts.fbx
//     -body Body_base -keys A,B -keyPrefix TShirt_ -hide X_OFF -disable Bra -outDir DIR
// Do not pass -nographics: the renders need a GPU. -extra is a preview garment and is not saved.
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
using Object = UnityEngine.Object;

public static class OutfitCheck
{
    private const float PositionTolerance = 0.0005f;
    private const float AngleTolerance = 0.5f;
    private const int ImageSize = 900;
    private const int BothSides = 0;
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
        var outfit = Dress(avatar, outfitPath, new Color(0.25f, 0.42f, 0.72f));
        var cloth = outfit.GetComponentInChildren<SkinnedMeshRenderer>();
        Synchronize(cloth, body, List("keys"), Argument("keyPrefix"));
        PrefabUtility.SaveAsPrefabAsset(outfit, Path.ChangeExtension(outfitPath, ".prefab"));
        foreach (var path in List("extra")) Dress(avatar, path, new Color(0.12f, 0.12f, 0.14f));
        CompareBones(avatar, outfit);

        var clothName = cloth.name;
        // The build step refuses prefab instances; a clone has none.
        var source = avatar;
        avatar = Object.Instantiate(source);
        source.SetActive(false);
        AvatarProcessor.ProcessAvatar(avatar);
        var built = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).First(r => r.name == clothName);
        body = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true).First(r => r.name == Argument("body"));
        CheckBuilt(avatar, built, body);
        Render(avatar, built, body, outDir);
        Report(Problems.Count == 0 ? "RESULT ok" : "RESULT " + Problems.Count + " problems");
        EditorApplication.Exit(Problems.Count == 0 ? 0 : 2);
    }

    private static void SetKey(SkinnedMeshRenderer renderer, string name, float value)
    {
        var index = renderer.sharedMesh.GetBlendShapeIndex(name);
        if (index < 0) Problem("missing Shape Key " + name + " on " + renderer.name);
        else renderer.SetBlendShapeWeight(index, value);
    }

    private static GameObject Dress(GameObject avatar, string path, Color color)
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

    private static void CompareBones(GameObject avatar, GameObject outfit)
    {
        var merge = outfit.GetComponentInChildren<ModularAvatarMergeArmature>();
        var target = merge.mergeTarget.Get(merge).transform;
        var targets = target.GetComponentsInChildren<Transform>(true).GroupBy(t => t.name).ToDictionary(g => g.Key, g => g.First());
        float distance = 0, angle = 0;
        foreach (var bone in merge.transform.GetComponentsInChildren<Transform>(true).Where(t => t != merge.transform))
        {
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
    }

    private static void CheckBuilt(GameObject avatar, SkinnedMeshRenderer cloth, SkinnedMeshRenderer body)
    {
        if (cloth.bones.Any(bone => bone == null)) Problem("the built garment has missing bones");
        var bodyBones = new HashSet<Transform>(body.bones.Where(bone => bone != null));
        var weights = cloth.sharedMesh.boneWeights;
        var used = weights.SelectMany(w => new[]
            { (w.boneIndex0, w.weight0), (w.boneIndex1, w.weight1), (w.boneIndex2, w.weight2), (w.boneIndex3, w.weight3) })
            .Where(pair => pair.Item2 > 0).Select(pair => cloth.bones[pair.Item1]).Distinct().ToArray();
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

    private static void Render(GameObject avatar, SkinnedMeshRenderer cloth, SkinnedMeshRenderer body, string outDir)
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
        camera.orthographic = true;
        camera.orthographicSize = 0.42f;
        camera.nearClipPlane = 0.01f;
        camera.clearFlags = CameraClearFlags.SolidColor;
        camera.backgroundColor = new Color(0.8f, 0.8f, 0.8f);
        var center = cloth.bounds.center;

        // (bone, world axis, degrees); the avatar stands in T-pose facing +Z, its left arm along -X.
        void Turn(HumanBodyBones bone, Vector3 axis, float degrees) =>
            bones[bone].rotation = Quaternion.AngleAxis(degrees, axis) * bones[bone].rotation;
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
            File.WriteAllBytes(Path.Combine(outDir, "unity_" + label + ".png"), image.EncodeToPNG());
            RenderTexture.active = null;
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
        foreach (var key in List("keys"))
        {
            SetKey(body, key, 100);
            SetKey(cloth, Argument("keyPrefix") + key, 100);
            Shoot(key + "_front", 30);
            Shoot(key + "_side", 90);
            SetKey(body, key, 0);
            SetKey(cloth, Argument("keyPrefix") + key, 0);
        }
    }
}
