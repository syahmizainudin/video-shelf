<!-- The top of the series grid and of a series: the title, how much there is, and Folders. Its look is the block
     "harbor header" in videoshelf/ui.html, the same in cbz-shelf and rpgm-shelf. -->
<script>
  let { count = "", manage = false, onFolders } = $props();
</script>

<header class="page-head">
  <h1><a href="#/">Video</a></h1>
  <span class="count">{count}</span>
  {#if manage}<button onclick={onFolders}>Folders</button>{/if}
</header>
